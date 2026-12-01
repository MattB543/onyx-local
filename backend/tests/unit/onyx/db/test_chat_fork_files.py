"""File copies made while forking a chat.

- Blob copies are cleaned up even when a copy fails part-way (raw blob saved,
  plaintext companion not).
- Generated files (`CHAT_IMAGE_GEN`: generated images and code-interpreter
  outputs) are readable only through their stamped chat session. A branch gets
  its own copies, stamped with the branch, so it stays readable when it is shared
  alone or when the source is deleted. A copy is made only of a file of the
  source chat, so a branch never widens access to a file.

The generated-file tests run `fork_chat_session` and the hard-delete cleanup
against `_FakeDb`. It holds ORM objects in memory and answers each statement
with SQLAlchemy's own criteria evaluator, so the WHERE clauses under test are
the real ones (the access check included).

The last section covers what upstream's shared chat runtime saves for a
response (its outcome, each model generation, each tool result, child-agent
sessions). A branch must carry all of it, with the ids that embed message ids
remapped: a reopened chat is replayed from these rows and the next message's
prompt is built from them.
"""

import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from io import BytesIO
from types import SimpleNamespace
from typing import IO, Any
from unittest.mock import MagicMock, call, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Delete
from sqlalchemy.orm import class_mapper, evaluator
from sqlalchemy.sql import operators, visitors
from sqlalchemy.sql.elements import BinaryExpression
from sqlalchemy.sql.selectable import CTE, Join

from onyx.access.access import user_can_access_chat_file
from onyx.agents.models import (
    ExecutionStatus,
    InputSource,
    MessageDelivery,
    RunFailureKind,
    RunStatus,
)
from onyx.chat.mention_models import PickedSkillMessage, RecordedSkillMention
from onyx.chat.models import SavedToolQuestion
from onyx.configs.constants import CHAT_OUTPUT_FILE_ORIGINS, FileOrigin, MessageType
from onyx.context.search.models import BaseFilters
from onyx.db import chat as chat_db
from onyx.db.chat import (
    ForkResult,
    _copied_descriptors,
    _delete_copied_files,
    _fork_accepted_inputs,
    _fork_runtime_message_id,
    _ForkFileRemap,
    delete_messages_and_files_from_chat_session,
    fork_chat_session,
)
from onyx.db.chat_response import read_response_steps
from onyx.db.enums import (
    ChatArtifactIndexStatus,
    ChatSessionSharedStatus,
    QuestionAnsweredVia,
    QuestionOutcome,
)
from onyx.db.file_record import FileRecordNotFoundError
from onyx.db.models import (
    AcceptedChatInput,
    ChatArtifact,
    ChatArtifactVersion,
    ChatInput,
    ChatMessage,
    ChatResponseCheckpoint,
    ChatResponseItem,
    ChatSession,
    FileRecord,
    QuestionRequest,
    StoredToolResult,
    Tool,
    ToolCall,
)
from onyx.file_store.constants import INCOGNITO_SESSION_METADATA_KEY
from onyx.file_store.models import ChatFileType, FileDescriptor
from onyx.file_store.utils import (
    build_frontend_file_url,
    build_full_frontend_file_url,
    chat_image_gen_metadata,
    plaintext_file_name_for_id,
)
from onyx.llm.models import AssistantMessage, TextContent
from onyx.llm.models import ToolCall as ModelToolCall
from onyx.tools.constants import (
    FILE_READER_TOOL_ID,
    IMAGE_GENERATION_TOOL_ID,
    PYTHON_TOOL_ID,
)
from onyx.tools.models import (
    CapabilityEntry,
    FileReadResult,
    GeneratedImage,
    IntegrationEntry,
    LlmPythonExecutionResult,
    PythonExecutionFile,
    ToolOptions,
)
from onyx.tools.tool_implementations.code_mode.models import (
    CodeModeCall,
    CodeModeExecutionResult,
)
from onyx.tools.tool_implementations.images.models import FinalImageGenerationResponse
from onyx.tools.tool_implementations.question.models import (
    QuestionToolDetails,
    ToolQuestionAnswer,
)
from onyx.tools.tool_implementations.sandbox.models import (
    ArtifactPublished,
    PublishedFile,
    PublishedFiles,
)

PRIVATE = ChatSessionSharedStatus.PRIVATE
PUBLIC = ChatSessionSharedStatus.PUBLIC


def _file_store(fail_on_plaintext: bool) -> MagicMock:
    store = MagicMock()
    store.read_file_record.return_value = MagicMock(
        display_name="notes.txt",
        file_origin="chat_upload",
        file_type="text/plain",
        file_metadata=None,
    )
    store.read_file.return_value.__enter__.return_value = BytesIO(b"x")
    store.has_file.return_value = True
    if fail_on_plaintext:
        store.save_file.side_effect = [None, RuntimeError("plaintext write failed")]
    return store


def test_partial_copy_is_registered_and_cleaned_up() -> None:
    store = _file_store(fail_on_plaintext=True)
    file_map: dict[str, str] = {}
    descriptor: FileDescriptor = {
        "id": "old-id",
        "type": ChatFileType.PLAIN_TEXT,
        "name": "notes.txt",
    }

    with pytest.raises(RuntimeError):
        _copied_descriptors([descriptor], file_map, store, uuid4())

    # The raw blob was written before the failure; its id must be tracked.
    assert list(file_map) == ["old-id"]
    new_id = file_map["old-id"]
    assert store.save_file.call_args_list[0].kwargs["file_id"] == new_id
    # Only generated files carry a session stamp.
    assert store.save_file.call_args_list[0].kwargs["file_metadata"] is None

    _delete_copied_files(store, file_map)
    assert store.delete_file.call_args_list == [
        call(new_id, error_on_missing=False),
        call(plaintext_file_name_for_id(new_id), error_on_missing=False),
    ]


def test_user_file_descriptors_are_shared_not_copied() -> None:
    store = _file_store(fail_on_plaintext=False)
    file_map: dict[str, str] = {}
    descriptor: FileDescriptor = {
        "id": "old-id",
        "type": ChatFileType.PLAIN_TEXT,
        "name": "notes.txt",
        "user_file_id": "uf-1",
    }

    assert _copied_descriptors([descriptor], file_map, store, uuid4()) == [descriptor]
    assert file_map == {}
    store.save_file.assert_not_called()


# --- Generated files (CHAT_IMAGE_GEN) ---

_IMAGE_TOOL = 1
_PYTHON_TOOL = 2
# A tool that returns free text, such as a research agent or a custom tool.
_TEXT_TOOL = 3
_FILE_READER_TOOL = 4


class _Rows:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[Any, ...]]:
        return self._rows

    def first(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def tuples(self) -> "_Rows":
        return self

    def yield_per(self, _num: int) -> "_Rows":
        return self

    def partitions(self) -> Iterator[list[tuple[Any, ...]]]:
        if self._rows:
            yield self._rows

    def __iter__(self) -> Iterator[tuple[Any, ...]]:
        return iter(self._rows)


class _Scalars:
    def __init__(self, values: list[Any]) -> None:
        self._values = values

    def all(self) -> list[Any]:
        return self._values

    def __iter__(self) -> Iterator[Any]:
        return iter(self._values)

    def unique(self) -> "_Scalars":
        return self


class _FakeDb:
    """The part of a `Session` that the fork and the cleanup use. Statements
    are evaluated against the stored objects, never answered by hand."""

    def __init__(self) -> None:
        self.rows: list[Any] = []
        self._next_id = 1

    def add(self, obj: Any) -> None:
        self.rows.append(obj)
        self.flush()

    def flush(self) -> None:
        for obj in self.rows:
            if hasattr(type(obj), "id") and obj.id is None:
                if isinstance(obj, ChatSession):
                    obj.id = uuid4()
                else:
                    obj.id = self._next_id
                    self._next_id += 1

    def commit(self) -> None:
        self.flush()

    def rollback(self) -> None:
        raise AssertionError("the fork failed")

    def get(self, model: type, key: Any) -> Any:
        key_name = class_mapper(model).primary_key[0].name
        return next(
            (
                row
                for row in self.rows
                if isinstance(row, model) and getattr(row, key_name) == key
            ),
            None,
        )

    def _descendant_session_ids(self, descendants: CTE) -> list[UUID]:
        """The ids that `session_descendants` yields. The root filter is the
        statement's own; the recursive step (a session created by a message of
        a session already in the set) is walked over the stored rows, because
        the criteria evaluator cannot run a recursive CTE."""
        roots = descendants.element.selects[0]  # ty: ignore[unresolved-attribute]
        ids = [row.id for row in self._matching(ChatSession, roots.whereclause)]
        grew = True
        while grew:
            grew = False
            for session in [r for r in self.rows if isinstance(r, ChatSession)]:
                if session.id in ids or session.spawned_by_message_id is None:
                    continue
                creator = self.get(ChatMessage, session.spawned_by_message_id)
                if creator is not None and creator.chat_session_id in ids:
                    ids.append(session.id)
                    grew = True
        return ids

    def _inline_descendants(self, whereclause: Any) -> Any:
        """Replace `col IN (SELECT id FROM session_descendants)` with the ids."""

        def replace(element: Any, **_kw: Any) -> Any:
            if (
                not isinstance(element, BinaryExpression)
                or element.operator is not operators.in_op
            ):
                return None
            subquery = element.right
            while not hasattr(subquery, "get_final_froms"):
                if not hasattr(subquery, "element"):
                    return None
                subquery = subquery.element
            froms = subquery.get_final_froms()
            if len(froms) != 1 or not isinstance(froms[0], CTE):
                return None
            if froms[0].name != "session_descendants":
                return None
            return element.left.in_(self._descendant_session_ids(froms[0]))

        return visitors.replacement_traverse(whereclause, {}, replace)

    def _matching(self, entity: type, whereclause: Any) -> list[Any]:
        rows = [row for row in self.rows if isinstance(row, entity)]
        if whereclause is None:
            return rows
        matches = evaluator._EvaluatorCompiler(entity).process(
            self._inline_descendants(whereclause)
        )
        return [row for row in rows if matches(row) is True]

    def _versions_of_matching_artifacts(self, stmt: Any) -> list[Any] | None:
        """The rows of `SELECT chat_artifact_version ... JOIN chat_artifact
        WHERE <artifact criteria>` (the hard chat delete reads a chat's
        published files that way, upstream #18262); None for any other
        statement. The WHERE clause is the statement's own, evaluated against
        the artifacts; the join is the foreign key."""
        froms = stmt.get_final_froms()
        if len(froms) != 1 or not isinstance(froms[0], Join):
            return None
        tables = {froms[0].left, froms[0].right}
        if tables != {ChatArtifactVersion.__table__, ChatArtifact.__table__}:
            raise AssertionError(f"the fake database cannot run this join: {stmt}")
        artifact_ids = {
            artifact.id for artifact in self._matching(ChatArtifact, stmt.whereclause)
        }
        return [
            row
            for row in self.rows
            if isinstance(row, ChatArtifactVersion) and row.artifact_id in artifact_ids
        ]

    def _select(self, stmt: Any) -> list[tuple[Any, ...]]:
        columns = stmt.column_descriptions
        entity = columns[0]["entity"]
        joined = self._versions_of_matching_artifacts(stmt)
        if joined is not None:
            return [
                tuple(getattr(row, column["name"]) for column in columns)
                for row in joined
            ]
        return [
            tuple(
                row if column["expr"] is entity else getattr(row, column["name"])
                for column in columns
            )
            for row in self._matching(entity, stmt.whereclause)
        ]

    def execute(self, stmt: Any) -> _Rows:
        if isinstance(stmt, Delete):
            entity = stmt.entity_description["entity"]
            for row in self._matching(entity, stmt.whereclause):
                self.rows.remove(row)
            return _Rows([])
        return _Rows(self._select(stmt))

    def scalars(self, stmt: Any) -> _Scalars:
        return _Scalars([row[0] for row in self._select(stmt)])


class _FakeFileStore:
    """In-memory file store. Its records are `FileRecord` rows of the fake
    database, as they are in each real backend."""

    def __init__(self, db: _FakeDb) -> None:
        self._db = db
        self.blobs: dict[str, bytes] = {}

    def save_file(
        self,
        content: IO[bytes],
        display_name: str | None,
        file_origin: FileOrigin,
        file_type: str,
        file_metadata: dict[str, Any] | None = None,
        file_id: str | None = None,
    ) -> str:
        file_id = file_id or str(uuid4())
        self._db.rows.append(
            FileRecord(
                file_id=file_id,
                display_name=display_name,
                file_origin=file_origin,
                file_type=file_type,
                file_metadata=file_metadata,
                bucket_name="bucket",
                object_key=file_id,
            )
        )
        self.blobs[file_id] = content.read()
        return file_id

    def read_file_record(self, file_id: str) -> FileRecord:
        record = self._db.get(FileRecord, file_id)
        if record is None:
            raise FileRecordNotFoundError(file_id)
        return record

    @contextmanager
    def read_file(
        self,
        file_id: str,
        mode: str | None = None,  # noqa: ARG002
        use_tempfile: bool = False,  # noqa: ARG002
    ) -> Iterator[IO[bytes]]:
        yield BytesIO(self.blobs[file_id])

    def has_file(self, file_id: str, file_origin: FileOrigin, file_type: str) -> bool:
        record = self._db.get(FileRecord, file_id)
        return (
            record is not None
            and record.file_origin == file_origin
            and record.file_type == file_type
        )

    def delete_file(self, file_id: str, error_on_missing: bool = True) -> None:
        record = self._db.get(FileRecord, file_id)
        if record is None:
            if error_on_missing:
                raise FileRecordNotFoundError(file_id)
            return
        self._db.rows.remove(record)
        del self.blobs[file_id]
        # chat_artifact_version: `file_id` is ON DELETE CASCADE,
        # `thumbnail_file_id` is ON DELETE SET NULL.
        for row in list(self._db.rows):
            if not isinstance(row, ChatArtifactVersion):
                continue
            if row.file_id == file_id:
                self._db.rows.remove(row)
            elif row.thumbnail_file_id == file_id:
                row.thumbnail_file_id = None


class _Chat:
    """A source chat owned by `owner`. Messages are added in order."""

    def __init__(self, source_status: ChatSessionSharedStatus = PRIVATE) -> None:
        self.owner = SimpleNamespace(id=uuid4())
        self.reader = SimpleNamespace(id=uuid4())
        self.db = _FakeDb()
        self.store = _FakeFileStore(self.db)
        for tool_id, in_code_tool_id in (
            (_IMAGE_TOOL, IMAGE_GENERATION_TOOL_ID),
            (_PYTHON_TOOL, PYTHON_TOOL_ID),
            (_TEXT_TOOL, None),
            (_FILE_READER_TOOL, FILE_READER_TOOL_ID),
        ):
            self.db.rows.append(Tool(id=tool_id, in_code_tool_id=in_code_tool_id))
        self.source = self.session(self.owner.id, source_status)
        self._last = self._add_message("", MessageType.SYSTEM)

    def session(
        self,
        user_id: UUID,
        shared_status: ChatSessionSharedStatus = PRIVATE,
    ) -> ChatSession:
        session = ChatSession(user_id=user_id, shared_status=shared_status)
        session.deleted = False
        self.db.add(session)
        return session

    def file(
        self,
        stamp: ChatSession | None,
        content: bytes = b"png",
        file_origin: FileOrigin = FileOrigin.CHAT_IMAGE_GEN,
        extra_metadata: dict[str, Any] | None = None,
    ) -> str:
        """A stored file. `stamp=None` is a legacy generated file."""
        metadata = {
            **(chat_image_gen_metadata(stamp.id) if stamp is not None else {}),
            **(extra_metadata or {}),
        }
        return self.store.save_file(
            content=BytesIO(content),
            display_name="generated",
            file_origin=file_origin,
            file_type="image/png",
            file_metadata=metadata or None,
        )

    def _add_message(
        self,
        text: str,
        message_type: MessageType,
        files: list[FileDescriptor] | None = None,
        reasoning: str | None = None,
    ) -> ChatMessage:
        parent = getattr(self, "_last", None)
        message = ChatMessage(
            chat_session_id=self.source.id,
            parent_message_id=parent.id if parent is not None else None,
            message=text,
            token_count=1,
            message_type=message_type,
            files=files,
            reasoning_tokens=reasoning,
        )
        self.db.add(message)
        self._last = message
        return message

    def user(self, text: str) -> ChatMessage:
        return self._add_message(text, MessageType.USER)

    def assistant(
        self,
        text: str,
        tool_calls: list[ToolCall] | None = None,
        files: list[FileDescriptor] | None = None,
        reasoning: str | None = None,
    ) -> ChatMessage:
        message = self._add_message(text, MessageType.ASSISTANT, files, reasoning)
        for tool_call in tool_calls or []:
            tool_call.parent_chat_message_id = message.id
        message.tool_calls = tool_calls or []
        return message

    def tool_call(
        self,
        tool_id: int | None,
        response: str,
        generated_images: list[dict] | None = None,
        arguments: dict[str, Any] | None = None,
        reasoning: str | None = None,
        parent: ToolCall | None = None,
    ) -> ToolCall:
        tool_call = ToolCall(
            chat_session_id=self.source.id,
            parent_tool_call_id=parent.id if parent is not None else None,
            turn_number=0,
            tab_index=0,
            tool_id=tool_id,
            tool_call_id=f"call_{uuid4()}",
            reasoning_tokens=reasoning,
            tool_call_arguments=arguments or {},
            tool_call_response=response,
            tool_call_tokens=1,
            generated_images=generated_images,
        )
        self.db.add(tool_call)
        return tool_call

    def image_call(self, file_id: str) -> ToolCall:
        return self.tool_call(
            _IMAGE_TOOL,
            response=json.dumps([{"file_id": file_id, "revised_prompt": "a cat"}]),
            generated_images=[_image(file_id)],
        )

    def python_call(self, file_id: str) -> ToolCall:
        return self.tool_call(_PYTHON_TOOL, response=_python_response(file_id))

    def fork(
        self,
        at: ChatMessage,
        branch_status: ChatSessionSharedStatus = PRIVATE,
        summary: ChatMessage | None = None,
    ) -> ForkResult:
        with (
            patch("onyx.db.chat.get_default_file_store", return_value=self.store),
            patch("onyx.db.chat.find_summary_for_branch", return_value=summary),
        ):
            result = fork_chat_session(
                self.db,  # ty: ignore[invalid-argument-type]
                self.owner,  # ty: ignore[invalid-argument-type]
                self.source,
                at.id,
            )
        result.chat_session.shared_status = branch_status
        result.chat_session.deleted = False
        return result

    def messages(self, session: ChatSession) -> list[ChatMessage]:
        return [
            row
            for row in self.db.rows
            if isinstance(row, ChatMessage)
            and row.chat_session_id == session.id
            and row.message_type != MessageType.SYSTEM
        ]

    def tool_calls(self, session: ChatSession) -> list[ToolCall]:
        return [
            row
            for row in self.db.rows
            if isinstance(row, ToolCall) and row.chat_session_id == session.id
        ]

    def files_of(self, session: ChatSession) -> set[str]:
        """Ids of the generated files stamped with `session`."""
        stamp = chat_image_gen_metadata(session.id)
        return {
            row.file_id
            for row in self.db.rows
            if isinstance(row, FileRecord)
            and isinstance(row.file_metadata, dict)
            and stamp.items() <= row.file_metadata.items()
        }

    def stored(self) -> set[str]:
        return set(self.store.blobs)

    def can_read(self, user: SimpleNamespace, file_id: str) -> bool:
        """Whether the chat-session stamp lets `user` read the file: every
        other way to a file in `user_can_access_chat_file` is closed here."""
        record = self.store.read_file_record(file_id)
        # What `get_chat_output_file_row` reads: the chat of a published file
        # or a thumbnail is the chat of its version's artifact.
        version = next(
            (
                row
                for row in self.db.rows
                if isinstance(row, ChatArtifactVersion)
                and file_id in (row.file_id, row.thumbnail_file_id)
            ),
            None,
        )
        artifact = (
            self.db.get(ChatArtifact, version.artifact_id)
            if version is not None
            else None
        )
        output_row = (
            (
                record.file_origin,
                record.file_metadata,
                artifact.chat_session_id if artifact is not None else None,
            )
            if record.file_origin in CHAT_OUTPUT_FILE_ORIGINS
            else None
        )
        access = "onyx.access.access"
        with (
            patch(f"{access}.user_owns_user_file", return_value=False),
            patch(f"{access}._user_owns_chat_upload", return_value=False),
            patch(
                f"{access}.user_can_access_persona_attached_file", return_value=False
            ),
            patch(f"{access}.user_can_access_chat_message_file", return_value=False),
            patch(f"{access}.get_chat_output_file_row", return_value=output_row),
            patch(f"{access}.is_crm_profile_picture_file", return_value=False),
            patch(f"{access}._user_can_access_connector_file", return_value=False),
        ):
            return user_can_access_chat_file(
                file_id,
                user,  # ty: ignore[invalid-argument-type]
                self.db,  # ty: ignore[invalid-argument-type]
            )

    def _delete_artifact_files(self, file_ids: Sequence[str]) -> None:
        """What upstream's `delete_chat_artifact_files` deletes: each published
        file with its version's thumbnail and preview. The real one opens its
        own sessions and locks the version rows (#18645), which the fake
        database has no part in."""
        for file_id in file_ids:
            for row in list(self.db.rows):
                if isinstance(row, ChatArtifactVersion) and row.file_id == file_id:
                    for linked in (row.thumbnail_file_id, row.preview_file_id):
                        if linked is not None:
                            self.store.delete_file(
                                file_id=linked, error_on_missing=False
                            )
                    # The file's delete cascades to its version.
                    self.db.rows.remove(row)
            self.store.delete_file(file_id=file_id, error_on_missing=False)

    def hard_delete(self, session: ChatSession) -> None:
        with (
            patch("onyx.db.chat.get_default_file_store", return_value=self.store),
            patch("onyx.db.chat.delete_orphaned_search_docs"),
            patch(
                "onyx.db.chat.delete_chat_artifact_files",
                side_effect=self._delete_artifact_files,
            ),
        ):
            delete_messages_and_files_from_chat_session(
                session.id,
                self.db,  # ty: ignore[invalid-argument-type]
            )
        self.db.rows = [
            row
            for row in self.db.rows
            if row is not session
            and not (isinstance(row, ToolCall) and row.chat_session_id == session.id)
            and not (
                isinstance(row, ChatArtifact) and row.chat_session_id == session.id
            )
        ]


def _image(file_id: str) -> dict[str, Any]:
    return {
        "file_id": file_id,
        "url": build_frontend_file_url(file_id),
        "revised_prompt": "a cat",
        "shape": "square",
    }


def _python_response(file_id: str) -> str:
    return json.dumps(
        {
            "stdout": "",
            "generated_files": [
                {
                    "filename": "out.csv",
                    "file_link": build_full_frontend_file_url(file_id),
                }
            ],
        }
    )


def _only(values: set[str]) -> str:
    (value,) = values
    return value


def test_legacy_unstamped_output_copy_is_stamped_with_the_branch() -> None:
    chat = _Chat()
    old_id = chat.file(stamp=None, content=b"a,b")
    cited: FileDescriptor = {
        "id": old_id,
        "type": ChatFileType.TABULAR,
        "name": "out.csv",
    }
    chat.user("Make a csv")
    answer = chat.assistant(
        f"[out.csv]({build_full_frontend_file_url(old_id)})",
        tool_calls=[chat.python_call(old_id)],
        files=[cited],
    )

    branch = chat.fork(answer).chat_session

    # One copy, although the tool call and the message both point at the file.
    new_id = _only(chat.files_of(branch))
    assert chat.store.blobs[new_id] == b"a,b"
    assert chat.store.read_file_record(new_id).file_origin == FileOrigin.CHAT_IMAGE_GEN
    # The source row is not changed.
    assert chat.store.read_file_record(old_id).file_metadata is None

    _, message = chat.messages(branch)
    assert message.files == [{**cited, "id": new_id}]
    assert message.message == f"[out.csv]({build_full_frontend_file_url(new_id)})"
    (tool_call,) = chat.tool_calls(branch)
    assert tool_call.tool_call_response == _python_response(new_id)

    # Before the copy was stamped, the legacy rule let every user read it.
    assert chat.can_read(chat.owner, new_id)
    assert not chat.can_read(chat.reader, new_id)


def test_stamped_image_is_copied_once_and_remapped() -> None:
    chat = _Chat()
    old_id = chat.file(stamp=chat.source)
    chat.user("Draw a cat")
    first_call = chat.image_call(old_id)
    chat.assistant(
        f"![cat]({build_frontend_file_url(old_id)})", tool_calls=[first_call]
    )
    chat.user("Now with a hat")
    edit = chat.tool_call(
        _IMAGE_TOOL, response="[]", arguments={"reference_image_file_ids": [old_id]}
    )
    chat.tool_call(
        _IMAGE_TOOL, response="[]", generated_images=[_image(old_id)], parent=edit
    )
    last = chat.assistant("Edited.", tool_calls=[edit])

    branch = chat.fork(last).chat_session

    new_id = _only(chat.files_of(branch))
    assert new_id != old_id
    assert chat.store.blobs[new_id] == b"png"
    assert chat.files_of(chat.source) == {old_id}

    image_call, edit_call, nested_call = chat.tool_calls(branch)
    assert image_call.generated_images == [_image(new_id)]
    assert json.loads(image_call.tool_call_response) == [
        {"file_id": new_id, "revised_prompt": "a cat"}
    ]
    assert edit_call.tool_call_arguments == {"reference_image_file_ids": [new_id]}
    assert nested_call.generated_images == [_image(new_id)]
    assert chat.messages(branch)[1].message == (
        f"![cat]({build_frontend_file_url(new_id)})"
    )

    # The source rows still point at the source file.
    assert first_call.generated_images == [_image(old_id)]
    assert edit.tool_call_arguments == {"reference_image_file_ids": [old_id]}


def test_reader_of_a_public_branch_reads_the_copy_not_the_private_source_file() -> None:
    chat = _Chat()
    old_id = chat.file(stamp=chat.source)
    chat.user("Draw a cat")
    answer = chat.assistant("Done.", tool_calls=[chat.image_call(old_id)])

    branch = chat.fork(answer, branch_status=PUBLIC).chat_session

    new_id = _only(chat.files_of(branch))
    assert chat.can_read(chat.reader, new_id)
    assert not chat.can_read(chat.reader, old_id)
    assert chat.can_read(chat.owner, new_id)

    # A deleted branch does not share its copy, and since upstream #18645 a
    # deleted chat's files are closed to its owner too.
    branch.deleted = True
    assert not chat.can_read(chat.reader, new_id)
    assert not chat.can_read(chat.owner, new_id)
    branch.deleted = False
    assert chat.can_read(chat.owner, new_id)

    # Hard delete of the source removes the session that authorizes its file.
    # The branch keeps its copy.
    chat.hard_delete(chat.source)
    assert not chat.can_read(chat.owner, old_id)
    assert chat.can_read(chat.owner, new_id)
    assert chat.can_read(chat.reader, new_id)


def test_non_reader_cannot_read_the_copy_in_a_private_branch() -> None:
    # The source is public: its stamp on the copy would open the private branch.
    chat = _Chat(source_status=PUBLIC)
    old_id = chat.file(stamp=chat.source)
    chat.user("Draw a cat")
    answer = chat.assistant("Done.", tool_calls=[chat.image_call(old_id)])

    branch = chat.fork(answer).chat_session

    new_id = _only(chat.files_of(branch))
    assert chat.can_read(chat.reader, old_id)
    assert not chat.can_read(chat.reader, new_id)
    assert chat.can_read(chat.owner, new_id)


def test_branch_copies_only_the_generated_files_of_the_source_chat() -> None:
    """A shared branch gives its readers each copy. A file that the source chat
    only names must stay behind, also when the same user owns it."""
    chat = _Chat()
    own_id = chat.file(stamp=chat.source)
    other_chat = chat.session(chat.owner.id)
    other_image = chat.file(stamp=other_chat, content=b"other image")
    other_output = chat.file(stamp=other_chat, content=b"other output")
    legacy_id = chat.file(stamp=None, content=b"legacy")
    own_named_id = chat.file(stamp=chat.source, content=b"named only")
    upload_id = chat.file(stamp=None, file_origin=FileOrigin.CHAT_UPLOAD)

    report = _python_response(other_output)
    chat.user("Research, then draw")
    answer = chat.assistant(
        "Done.",
        tool_calls=[
            chat.image_call(own_id),
            # Free text of another tool, in the shape of a code-interpreter result.
            chat.tool_call(_TEXT_TOOL, response=report),
            chat.tool_call(_TEXT_TOOL, response=_python_response(legacy_id)),
            chat.tool_call(_TEXT_TOOL, response=_python_response(own_named_id)),
            # Typed fields that point at a file of another chat, or of another kind.
            chat.python_call(other_output),
            chat.python_call(upload_id),
            chat.python_call(str(uuid4())),
            chat.tool_call(
                _IMAGE_TOOL,
                response="[]",
                arguments={"reference_image_file_ids": [other_image, legacy_id]},
            ),
        ],
    )

    branch = chat.fork(answer, branch_status=PUBLIC).chat_session

    new_id = _only(chat.files_of(branch))
    assert chat.store.blobs[new_id] == b"png"
    assert chat.can_read(chat.reader, new_id)
    assert not chat.can_read(chat.reader, other_image)
    assert not chat.can_read(chat.reader, other_output)

    image_call, *others = chat.tool_calls(branch)
    assert image_call.generated_images == [_image(new_id)]
    source_calls = chat.tool_calls(chat.source)[1:]
    assert [tc.tool_call_response for tc in others] == [
        tc.tool_call_response for tc in source_calls
    ]
    assert [tc.tool_call_arguments for tc in others] == [
        tc.tool_call_arguments for tc in source_calls
    ]


def test_branch_of_an_older_branch_copies_the_files_of_its_origin() -> None:
    """A branch made before the fork copied generated files points at the
    files of the chat it was branched from."""
    chat = _Chat()
    origin = chat.session(chat.owner.id)
    chat.source.forked_from_chat_session_id = origin.id
    old_id = chat.file(stamp=origin)
    chat.user("Draw a cat")
    answer = chat.assistant("Done.", tool_calls=[chat.image_call(old_id)])

    branch = chat.fork(answer).chat_session

    new_id = _only(chat.files_of(branch))
    assert chat.tool_calls(branch)[0].generated_images == [_image(new_id)]

    # An origin that another user owns does not count.
    origin.user_id = chat.reader.id
    second = chat.fork(answer).chat_session
    assert chat.files_of(second) == set()
    assert chat.tool_calls(second)[0].generated_images == [_image(old_id)]


def test_prefill_of_a_fork_at_a_user_message_points_at_the_copy() -> None:
    chat = _Chat()
    old_id = chat.file(stamp=chat.source)
    chat.user("Draw a cat")
    chat.assistant("Done.", tool_calls=[chat.image_call(old_id)])
    follow_up = chat.user(f"Edit ![cat]({build_frontend_file_url(old_id)}) please")

    result = chat.fork(follow_up)

    new_id = _only(chat.files_of(result.chat_session))
    assert result.prefill_message == (
        f"Edit ![cat]({build_frontend_file_url(new_id)}) please"
    )


def test_links_are_rewritten_wherever_the_path_keeps_them() -> None:
    chat = _Chat()
    old_id = chat.file(stamp=chat.source)
    old_url = build_frontend_file_url(old_id)
    # An edited tree can put a link before the message that holds the file.
    first = chat.user(f"Compare with {old_url}")
    chat.assistant(f"Thinking of {old_url}", reasoning=f"Reason {old_url}")
    chat.user("Draw a cat")
    image_call = chat.image_call(old_id)
    image_call.reasoning_tokens = f"Plan {old_url}"
    last = chat.assistant("Done.", tool_calls=[image_call])
    summary = ChatMessage(
        chat_session_id=chat.source.id,
        parent_message_id=last.id,
        last_summarized_message_id=f"chat:{first.id}",
        message=f"Summary with {old_url}",
        token_count=1,
        message_type=MessageType.SUMMARY,
    )

    branch = chat.fork(last, summary=summary).chat_session

    new_url = build_frontend_file_url(_only(chat.files_of(branch)))
    messages = chat.messages(branch)
    assert [m.message for m in messages] == [
        f"Compare with {new_url}",
        f"Thinking of {new_url}",
        "Draw a cat",
        "Done.",
        f"Summary with {new_url}",
    ]
    # The summary stays a hidden SUMMARY row that covers the branch's own copy
    # of the cutoff message, hanging off the copy of its parent.
    copied_summary = messages[4]
    assert copied_summary.message_type == MessageType.SUMMARY
    assert copied_summary.last_summarized_message_id == f"chat:{messages[0].id}"
    assert copied_summary.parent_message_id == messages[3].id
    assert messages[0].id != first.id
    assert messages[1].reasoning_tokens == f"Reason {new_url}"
    assert chat.tool_calls(branch)[0].reasoning_tokens == f"Plan {new_url}"


def test_image_named_only_as_reference_or_in_a_response_is_copied() -> None:
    chat = _Chat()
    # Generated on a message outside the copied path, then used as a reference.
    reference_id = chat.file(stamp=chat.source, content=b"reference")
    # A row from before the `generated_images` column.
    response_only_id = chat.file(stamp=chat.source, content=b"response only")
    chat.user("Edit the cat")
    answer = chat.assistant(
        "Done.",
        tool_calls=[
            chat.tool_call(
                _IMAGE_TOOL,
                response=json.dumps(
                    [{"file_id": response_only_id, "revised_prompt": "a cat"}]
                ),
                arguments={"reference_image_file_ids": [reference_id]},
            )
        ],
    )

    branch = chat.fork(answer).chat_session

    (tool_call,) = chat.tool_calls(branch)
    arguments: dict[str, Any] = dict(tool_call.tool_call_arguments)
    (new_reference_id,) = arguments["reference_image_file_ids"]
    (new_response_only_id,) = [
        item["file_id"] for item in json.loads(tool_call.tool_call_response)
    ]
    assert chat.files_of(branch) == {new_reference_id, new_response_only_id}
    assert chat.store.blobs[new_reference_id] == b"reference"
    assert chat.store.blobs[new_response_only_id] == b"response only"


def test_only_typed_ids_and_chat_file_urls_are_rewritten() -> None:
    chat = _Chat()
    old_id = chat.file(stamp=chat.source)
    encoded_old_id = old_id.replace("-", "%2D")
    unrelated = (
        f"id {old_id}, https://example.com/docs/{old_id}?ref={old_id}, "
        f'{{"{old_id}": "key"}}, /api/chat/file/{old_id}abc, '
        f"/api/chat/file/{old_id}.bak"
    )
    chat.user("Draw a cat")
    answer = chat.assistant(
        f"{unrelated} "
        f"[a](/api/chat/file/{old_id}?download=1#page=2) "
        f"[b](https://onyx.example/api/chat/file/{old_id}). "
        f"[c](/api/chat/file/{encoded_old_id})",
        tool_calls=[
            chat.image_call(old_id),
            chat.tool_call(
                _PYTHON_TOOL,
                response=json.dumps({"stdout": unrelated, "generated_files": []}),
                arguments={"code": f"print('{old_id}')", old_id: "key"},
            ),
        ],
    )

    branch = chat.fork(answer).chat_session

    new_id = _only(chat.files_of(branch))
    assert chat.messages(branch)[1].message == (
        f"{unrelated} "
        f"[a](/api/chat/file/{new_id}?download=1#page=2) "
        f"[b](https://onyx.example/api/chat/file/{new_id}). "
        f"[c](/api/chat/file/{new_id})"
    )
    _, python_call = chat.tool_calls(branch)
    assert json.loads(python_call.tool_call_response)["stdout"] == unrelated
    assert python_call.tool_call_arguments == {
        "code": f"print('{old_id}')",
        old_id: "key",
    }


def test_file_reader_call_points_at_the_copy_of_the_file_it_read() -> None:
    chat = _Chat()
    old_id = chat.file(stamp=chat.source, content=b"a,b")
    cited: FileDescriptor = {
        "id": old_id,
        "type": ChatFileType.TABULAR,
        "name": "out.csv",
    }
    chat.user("Make a csv")
    chat.assistant(
        f"[out.csv]({build_full_frontend_file_url(old_id)})",
        tool_calls=[chat.python_call(old_id)],
        files=[cited],
    )
    chat.user("Read it back")

    def summary(file_id: str) -> str:
        # The summary that File Reader saves, and that replay sends as
        # `FileReaderResult`.
        return json.dumps(
            {
                "file_name": "out.csv",
                "file_id": file_id,
                "start_char": 0,
                "end_char": 3,
                "total_chars": 3,
                "preview_start": "a,b",
                "preview_end": "",
            }
        )

    answer = chat.assistant(
        "It holds a,b.",
        tool_calls=[
            chat.tool_call(
                _FILE_READER_TOOL,
                response=summary(old_id),
                arguments={"file_id": old_id, "start_char": 0, "num_chars": 100},
            ),
            # File Reader accepts each spelling that `UUID()` accepts.
            chat.tool_call(
                _FILE_READER_TOOL,
                response=summary(old_id),
                arguments={"file_id": old_id.upper()},
            ),
            # The id of another tool's argument with the same name stays.
            chat.tool_call(_TEXT_TOOL, response="ok", arguments={"file_id": old_id}),
        ],
    )

    branch = chat.fork(answer).chat_session

    new_id = _only(chat.files_of(branch))
    first_read, second_read, other = chat.tool_calls(branch)[1:]
    assert first_read.tool_call_arguments == {
        "file_id": new_id,
        "start_char": 0,
        "num_chars": 100,
    }
    assert first_read.tool_call_response == summary(new_id)
    assert second_read.tool_call_arguments == {"file_id": new_id}
    assert second_read.tool_call_response == summary(new_id)
    assert other.tool_call_arguments == {"file_id": old_id}


def test_link_to_a_file_of_a_sibling_response_gets_a_copy() -> None:
    """A message on the path can link to a generated file of the same chat that
    no tool call on the path names. Only a file with the source stamp counts."""
    chat = _Chat()
    sibling_id = chat.file(stamp=chat.source, content=b"sibling")
    other_chat = chat.session(chat.owner.id)
    other_id = chat.file(stamp=other_chat)
    legacy_id = chat.file(stamp=None)
    upload_id = chat.file(stamp=None, file_origin=FileOrigin.CHAT_UPLOAD)

    def text(file_id: str) -> str:
        return (
            f"Compare ![a]({build_frontend_file_url(file_id)}), "
            f"![b]({build_frontend_file_url(other_id)}), "
            f"![c]({build_frontend_file_url(legacy_id)}) and "
            f"![d]({build_frontend_file_url(upload_id)})."
        )

    chat.user(text(sibling_id))
    answer = chat.assistant("Done.")

    branch = chat.fork(answer, branch_status=PUBLIC).chat_session

    new_id = _only(chat.files_of(branch))
    assert chat.store.blobs[new_id] == b"sibling"
    assert chat.messages(branch)[0].message == text(new_id)
    assert chat.can_read(chat.reader, new_id)
    assert not chat.can_read(chat.reader, sibling_id)
    assert not chat.can_read(chat.reader, other_id)


def test_link_in_the_prefill_to_a_file_of_a_sibling_response_gets_a_copy() -> None:
    chat = _Chat()
    sibling_id = chat.file(stamp=chat.source, content=b"sibling")
    chat.user("Draw a cat")
    chat.assistant("Done.")
    follow_up = chat.user(f"Edit ![cat]({build_frontend_file_url(sibling_id)})")

    result = chat.fork(follow_up)

    new_id = _only(chat.files_of(result.chat_session))
    assert chat.store.blobs[new_id] == b"sibling"
    assert result.prefill_message == f"Edit ![cat]({build_frontend_file_url(new_id)})"


def test_percent_encoded_link_that_gets_a_copy_is_rewritten() -> None:
    """Discovery and rewriting decode a link the same way: any percent-encoded
    spelling of the id that earns a copy also ends up pointing at the copy."""
    chat = _Chat()
    sibling_id = chat.file(stamp=chat.source, content=b"sibling")
    encoded_id = f"%{ord(sibling_id[0]):02X}{sibling_id[1:]}".replace("-", "%2d")
    chat.user("Draw a cat")
    chat.assistant("Done.")
    follow_up = chat.user(f"Edit ![cat]({build_frontend_file_url(encoded_id)})")

    result = chat.fork(follow_up)

    new_id = _only(chat.files_of(result.chat_session))
    assert chat.store.blobs[new_id] == b"sibling"
    assert result.prefill_message == f"Edit ![cat]({build_frontend_file_url(new_id)})"


def test_malformed_link_never_reaches_the_file_lookup() -> None:
    """Message text can spell anything after the chat-file path. An encoded NUL
    makes the database driver raise, so such a link must be ignored, not looked
    up, and the fork must go through with the text unchanged."""
    malformed = [
        build_frontend_file_url("abc%00def"),
        build_frontend_file_url("%00"),
        build_frontend_file_url("abc%0Adef"),
        build_frontend_file_url("abc%FFdef"),
        build_frontend_file_url("abc%2Fdef"),
    ]
    for url in malformed:
        assert chat_db._chat_file_ids_in_text(f"see {url} here") == []
        assert chat_db._file_id_from_chat_file_url(url) is None

    chat = _Chat()
    chat.user("Draw a cat")
    chat.assistant("Done.")
    text = "Edit " + " and ".join(f"![x]({url})" for url in malformed)
    follow_up = chat.user(text)

    result = chat.fork(follow_up)

    assert not chat.files_of(result.chat_session)
    assert result.prefill_message == text


def test_reference_image_id_with_whitespace_gets_a_copy() -> None:
    """The image tool strips each reference id before it loads the file, and
    the saved argument keeps the spelling of the model."""
    chat = _Chat()
    reference_id = chat.file(stamp=chat.source, content=b"reference")
    other_chat = chat.session(chat.owner.id)
    other_id = chat.file(stamp=other_chat)
    chat.user("Edit the cat")
    answer = chat.assistant(
        "Done.",
        tool_calls=[
            chat.tool_call(
                _IMAGE_TOOL,
                response="[]",
                arguments={
                    "reference_image_file_ids": [
                        f" {reference_id}\n",
                        f" {other_id} ",
                    ]
                },
            )
        ],
    )

    branch = chat.fork(answer).chat_session

    new_id = _only(chat.files_of(branch))
    assert chat.store.blobs[new_id] == b"reference"
    (tool_call,) = chat.tool_calls(branch)
    assert tool_call.tool_call_arguments == {
        "reference_image_file_ids": [new_id, f" {other_id} "]
    }


def test_tool_call_without_a_tool_id_is_copied_as_free_text() -> None:
    """`tool_call.tool_id` is nullable. Such a call has no known kind, so its
    fields are copied as text and nothing in them earns a file copy."""
    chat = _Chat()
    image_id = chat.file(chat.source)
    chat.user("draw a cat")
    orphan = chat.tool_call(None, response=json.dumps([{"file_id": image_id}]))
    answer = chat.assistant("done", tool_calls=[orphan])

    branch = chat.fork(at=answer).chat_session

    (copy,) = chat.tool_calls(branch)
    assert copy.tool_id is None
    assert copy.tool_call_response == orphan.tool_call_response
    assert chat.files_of(branch) == set()


def test_copy_never_carries_the_incognito_stamp() -> None:
    chat = _Chat()
    incognito = {INCOGNITO_SESSION_METADATA_KEY: str(uuid4())}
    cited_id = chat.file(stamp=chat.source, extra_metadata=incognito)
    tool_only_id = chat.file(stamp=chat.source, extra_metadata=incognito)
    cited: FileDescriptor = {
        "id": cited_id,
        "type": ChatFileType.TABULAR,
        "name": "out.csv",
    }
    chat.user("Make a csv")
    answer = chat.assistant(
        "Done.",
        tool_calls=[chat.python_call(cited_id), chat.image_call(tool_only_id)],
        files=[cited],
    )

    branch = chat.fork(answer).chat_session

    # Incognito teardown deletes every file with the stamp, so a file that
    # only a tool call names is not copied, and the cited copy drops the stamp.
    new_id = _only(chat.files_of(branch))
    assert chat.store.read_file_record(new_id).file_metadata == (
        chat_image_gen_metadata(branch.id)
    )
    assert chat.messages(branch)[1].files == [{**cited, "id": new_id}]
    assert chat.tool_calls(branch)[1].generated_images == [_image(tool_only_id)]


def _chat_with_all_kinds_of_generated_files() -> tuple[_Chat, ChatSession, str]:
    """A source with a cited output, an uncited output and an image, and its
    branch. Returns the id of the cited source output."""
    chat = _Chat()
    cited_id = chat.file(stamp=chat.source, content=b"cited")
    uncited_id = chat.file(stamp=chat.source, content=b"uncited")
    image_id = chat.file(stamp=chat.source, content=b"image")
    chat.user("Make files")
    answer = chat.assistant(
        f"[out.csv]({build_full_frontend_file_url(cited_id)})",
        tool_calls=[
            chat.python_call(cited_id),
            chat.python_call(uncited_id),
            chat.image_call(image_id),
        ],
        files=[{"id": cited_id, "type": ChatFileType.TABULAR, "name": "out.csv"}],
    )
    branch = chat.fork(answer).chat_session
    return chat, branch, cited_id


# Hard delete removes the files of the deleted messages (`ChatMessage.files`).
# A file that only a tool call names stays in storage: a branch made before the
# fork copied generated files can still point at it.


def test_hard_delete_of_the_branch_keeps_the_source_files() -> None:
    chat, branch, _ = _chat_with_all_kinds_of_generated_files()
    source_files = chat.files_of(chat.source)
    branch_files = chat.files_of(branch)
    assert len(branch_files) == 3 and not branch_files & source_files
    (cited_copy_id,) = [f["id"] for f in chat.messages(branch)[1].files or []]

    chat.hard_delete(branch)

    assert chat.stored() == source_files | (branch_files - {cited_copy_id})
    assert all(chat.can_read(chat.owner, file_id) for file_id in source_files)


def test_hard_delete_of_the_source_keeps_the_branch_files() -> None:
    chat, branch, cited_id = _chat_with_all_kinds_of_generated_files()
    source_files = chat.files_of(chat.source)
    branch_files = chat.files_of(branch)

    chat.hard_delete(chat.source)

    assert chat.stored() == branch_files | (source_files - {cited_id})
    assert all(chat.can_read(chat.owner, file_id) for file_id in branch_files)


# --- What the shared chat runtime saves for a response ---


def _saved_step(
    chat: _Chat,
    response: ChatMessage,
    step_index: int,
    text: str = "",
    calls: list[ModelToolCall] | None = None,
    is_answer: bool = False,
    generation_status: ExecutionStatus = ExecutionStatus.COMPLETE,
) -> ChatResponseItem:
    """One saved model generation of `response`, as the runtime writes it."""
    item_id = f"{response.id}:{step_index}"
    item = ChatResponseItem(
        id=item_id,
        chat_message_id=response.id,
        step_index=step_index,
        message=AssistantMessage(
            id=item_id, content=[TextContent(text=text), *(calls or [])]
        ),
        generation_status=generation_status,
        is_answer=is_answer,
        rendering={"mode": "answer", "document_ids": ["doc-1"]},
    )
    chat.db.add(item)
    response.response_items.append(item)
    return item


def _saved_call(
    chat: _Chat,
    response: ChatMessage,
    call: ModelToolCall,
    tool_id: int | None,
    content: str,
    details: Any = None,
    step_index: int = 0,
    session: ChatSession | None = None,
    parent: ToolCall | None = None,
    operation_status: ExecutionStatus = ExecutionStatus.COMPLETE,
) -> ToolCall:
    """The saved record of one tool call of `response`. The output is in
    `result`; `legacy_response` and `generated_images` are empty, as the
    runtime leaves them."""
    tool_call = ToolCall(
        chat_session_id=(session or chat.source).id,
        parent_chat_message_id=response.id,
        parent_tool_call_id=parent.id if parent is not None else None,
        turn_number=step_index,
        tab_index=0,
        tool_id=tool_id,
        tool_call_id=call.id,
        tool_call_arguments=call.arguments,
        legacy_response="",
        tool_call_tokens=1,
        operation_status=operation_status,
        result=StoredToolResult(
            id=f"{response.id}:{step_index}:result:{call.id}",
            content=content,
            tool_call_id=call.id,
            tool_name=call.name,
            details=details,
        ),
    )
    chat.db.add(tool_call)
    response.tool_calls = [*(response.tool_calls or []), tool_call]
    return tool_call


def _saved_call_result(response: ChatMessage) -> StoredToolResult:
    """The saved result of the first tool call of a source response."""
    tool_calls = response.tool_calls or []
    result = tool_calls[0].result
    assert result is not None
    return result


def _copy_of(chat: _Chat, branch: ChatSession, source_message: ChatMessage) -> Any:
    """The branch's copy of a message of the source, with the relationships
    that the runtime's reader uses filled in from the stored rows."""
    # The tests' chats are linear, so the copies are in the source's order.
    copy = chat.messages(branch)[chat.messages(chat.source).index(source_message)]
    copy.response_items = [
        row
        for row in chat.db.rows
        if isinstance(row, ChatResponseItem) and row.chat_message_id == copy.id
    ]
    copy.tool_calls = [
        row
        for row in chat.db.rows
        if isinstance(row, ToolCall) and row.parent_chat_message_id == copy.id
    ]
    return copy


def test_runtime_message_ids_are_remapped_by_their_message_id() -> None:
    ids = {7: 70, 8: 80}
    assert _fork_runtime_message_id("chat:7", ids) == "chat:70"
    assert _fork_runtime_message_id("chat:7:context", ids) == "chat:70:context"
    assert _fork_runtime_message_id("8:2", ids) == "80:2"
    assert _fork_runtime_message_id("8:2:result:call_1", ids) == "80:2:result:call_1"
    assert _fork_runtime_message_id("run:8:input:0", ids) == "run:80:input:0"
    assert _fork_runtime_message_id("chat:8:step:1", ids) == "chat:80:step:1"
    # A file id inside the id follows the file copy.
    assert (
        _fork_runtime_message_id("chat:7:file:old", ids, {"old": "new"})
        == "chat:70:file:new"
    )
    # An id that names no copied message has no counterpart in the branch.
    assert _fork_runtime_message_id("chat:9", ids) is None
    assert _fork_runtime_message_id("77:0", ids) is None
    assert _fork_runtime_message_id("not-an-id", ids) is None
    assert _fork_runtime_message_id(None, ids) is None


def test_branch_carries_the_saved_response_so_it_replays_and_continues() -> None:
    chat = _Chat()
    chat.user("Who leads the team?")
    answer = chat.assistant("Ada leads it.")
    answer.response_status = RunStatus.COMPLETE
    call = ModelToolCall(id="call_1", name="lookup", arguments={"q": "team lead"})
    _saved_step(chat, answer, 0, calls=[call])
    _saved_step(chat, answer, 1, text="Ada leads it.", is_answer=True)
    _saved_call(chat, answer, call, _TEXT_TOOL, content='{"lead": "Ada"}')

    branch = chat.fork(answer).chat_session

    copy = _copy_of(chat, branch, answer)
    assert copy.id != answer.id
    assert copy.response_status == RunStatus.COMPLETE
    assert copy.response_failure is None

    # Item ids are primary keys and embed the message id, so each copy has
    # its own, and the saved generation carries the same id.
    items = sorted(copy.response_items, key=lambda item: item.step_index)
    assert [item.id for item in items] == [f"{copy.id}:0", f"{copy.id}:1"]
    assert [item.message.id for item in items] == [item.id for item in items]
    assert [item.is_answer for item in items] == [False, True]
    assert items[0].rendering == {"mode": "answer", "document_ids": ["doc-1"]}

    (tool_call,) = copy.tool_calls
    assert tool_call.chat_session_id == branch.id
    assert tool_call.operation_status == ExecutionStatus.COMPLETE
    assert tool_call.result is not None
    assert tool_call.result.id == f"{copy.id}:0:result:call_1"
    assert tool_call.result.text == '{"lead": "Ada"}'
    assert (tool_call.result.tool_call_id, tool_call.result.tool_name) == (
        "call_1",
        "lookup",
    )
    assert tool_call.tool_call_response == '{"lead": "Ada"}'

    # Upstream's own reader, which replay and the next prompt both use,
    # accepts the copied rows and returns the tool result with its call.
    steps = read_response_steps(copy)
    assert [step.message.text for step in steps] == ["", "Ada leads it."]
    assert steps[0].tools["call_1"].result is not None
    assert steps[0].tools["call_1"].result.text == '{"lead": "Ada"}'

    # The source is not changed.
    assert [item.id for item in answer.response_items] == [
        f"{answer.id}:0",
        f"{answer.id}:1",
    ]
    source_result = _saved_call_result(answer)
    assert source_result.id == f"{answer.id}:0:result:call_1"


def test_typed_results_of_the_runtime_point_at_the_copied_files() -> None:
    chat = _Chat()
    image_id = chat.file(stamp=chat.source)
    csv_id = chat.file(stamp=chat.source, content=b"a,b")
    chat.user("Draw a cat, then chart it")
    answer = chat.assistant(f"![cat]({build_frontend_file_url(image_id)})")
    answer.response_status = RunStatus.COMPLETE
    draw = ModelToolCall(id="call_draw", name="generate_image", arguments={})
    edit = ModelToolCall(
        id="call_edit",
        name="generate_image",
        arguments={"reference_image_file_ids": [image_id]},
    )
    chart = ModelToolCall(id="call_chart", name="python", arguments={"code": "x"})
    _saved_step(chat, answer, 0, calls=[draw, edit, chart])
    _saved_step(
        chat,
        answer,
        1,
        text=f"![cat]({build_frontend_file_url(image_id)})",
        is_answer=True,
    )
    # No `generated_images` column and no file id in the legacy response: the
    # files of a runtime tool call are named by its saved result only.
    _saved_call(
        chat,
        answer,
        draw,
        _IMAGE_TOOL,
        content=json.dumps([{"file_id": image_id, "revised_prompt": "a cat"}]),
        details=FinalImageGenerationResponse(
            generated_images=[GeneratedImage(**_image(image_id))]
        ),
    )
    _saved_call(chat, answer, edit, _IMAGE_TOOL, content="[]")
    _saved_call(
        chat,
        answer,
        chart,
        _PYTHON_TOOL,
        content="ran",
        details=LlmPythonExecutionResult(
            stdout="",
            stderr="",
            exit_code=0,
            timed_out=False,
            generated_files=[
                PythonExecutionFile(
                    filename="out.csv",
                    file_link=build_full_frontend_file_url(csv_id),
                )
            ],
        ),
    )

    branch = chat.fork(answer).chat_session

    new_ids = chat.files_of(branch)
    assert len(new_ids) == 2 and not new_ids & {image_id, csv_id}
    new_image_id = next(i for i in new_ids if chat.store.blobs[i] == b"png")
    (new_csv_id,) = new_ids - {new_image_id}

    copy = _copy_of(chat, branch, answer)
    by_call = {tc.tool_call_id: tc for tc in copy.tool_calls}
    drawn = by_call["call_draw"].result
    assert isinstance(drawn.details, FinalImageGenerationResponse)
    assert drawn.details.generated_images == [GeneratedImage(**_image(new_image_id))]
    assert json.loads(drawn.text) == [
        {"file_id": new_image_id, "revised_prompt": "a cat"}
    ]
    assert by_call["call_edit"].tool_call_arguments == {
        "reference_image_file_ids": [new_image_id]
    }
    charted = by_call["call_chart"].result
    assert isinstance(charted.details, LlmPythonExecutionResult)
    assert charted.details.generated_files[0].file_link == (
        build_full_frontend_file_url(new_csv_id)
    )

    # The saved generations too: the model is shown them again on the next
    # message, and the UI replays the answer text from them.
    first, last = sorted(copy.response_items, key=lambda item: item.step_index)
    edit_call = next(
        call for call in first.message.tool_calls if call.id == "call_edit"
    )
    assert edit_call.arguments == {"reference_image_file_ids": [new_image_id]}
    assert last.message.text == f"![cat]({build_frontend_file_url(new_image_id)})"

    # The source still points at its own files.
    source_details = _saved_call_result(answer).details
    assert isinstance(source_details, FinalImageGenerationResponse)
    assert source_details.generated_images == [GeneratedImage(**_image(image_id))]


def test_file_of_a_call_inside_a_code_mode_program_follows_the_copy() -> None:
    """Code mode (upstream, off by default) saves the calls of a program inside
    the result of its `execute_code` call. Nothing else names the image here."""
    chat = _Chat()
    image_id = chat.file(stamp=chat.source)
    chat.user("Draw a cat with a program")
    answer = chat.assistant("Done.")
    answer.response_status = RunStatus.COMPLETE
    program = ModelToolCall(
        id="call_code",
        name="execute_code",
        arguments={"code": "await generate_image(prompt='a cat')"},
    )
    _saved_step(chat, answer, 0, calls=[program])
    _saved_step(chat, answer, 1, text="Done.", is_answer=True)
    # The code mode tool is built per response and has no tool row.
    _saved_call(
        chat,
        answer,
        program,
        None,
        content="done",
        details=CodeModeExecutionResult(
            cell_id=1,
            status="completed",
            tool_call_count=1,
            calls=[
                CodeModeCall(
                    index=0,
                    id="call_code:0",
                    tool_name="generate_image",
                    function_name="generate_image",
                    arguments={"prompt": "a cat"},
                    content=build_frontend_file_url(image_id),
                    state="ok",
                    details=FinalImageGenerationResponse(
                        generated_images=[GeneratedImage(**_image(image_id))]
                    ),
                )
            ],
        ),
    )

    branch = chat.fork(answer).chat_session

    (new_image_id,) = chat.files_of(branch)
    assert new_image_id != image_id
    copy = _copy_of(chat, branch, answer)
    (tool_call,) = copy.tool_calls
    details = tool_call.result.details
    assert isinstance(details, CodeModeExecutionResult)
    (nested,) = details.calls
    assert isinstance(nested.details, FinalImageGenerationResponse)
    assert nested.details.generated_images == [GeneratedImage(**_image(new_image_id))]
    assert nested.content == build_frontend_file_url(new_image_id)

    # The source still points at its own file.
    source_details = _saved_call_result(answer).details
    assert isinstance(source_details, CodeModeExecutionResult)
    source_nested = source_details.calls[0].details
    assert isinstance(source_nested, FinalImageGenerationResponse)
    assert source_nested.generated_images == [GeneratedImage(**_image(image_id))]


def test_file_reader_result_of_the_runtime_points_at_the_copy() -> None:
    chat = _Chat()
    old_id = str(uuid4())
    chat.store.save_file(
        content=BytesIO(b"notes"),
        display_name="notes.txt",
        file_origin=FileOrigin.CHAT_UPLOAD,
        file_type="text/plain",
        file_id=old_id,
    )
    attached: FileDescriptor = {
        "id": old_id,
        "type": ChatFileType.PLAIN_TEXT,
        "name": "notes.txt",
    }
    chat._add_message("Read my notes", MessageType.USER, files=[attached])
    answer = chat.assistant("They say hello.")
    answer.response_status = RunStatus.COMPLETE
    read = ModelToolCall(
        id="call_read", name="read_file", arguments={"file_id": old_id}
    )
    _saved_step(chat, answer, 0, calls=[read])
    _saved_step(chat, answer, 1, text="They say hello.", is_answer=True)
    _saved_call(
        chat,
        answer,
        read,
        _FILE_READER_TOOL,
        content="File: notes.txt\n\nhello",
        details=FileReadResult(
            file_name="notes.txt",
            file_id=old_id,
            start_char=0,
            end_char=5,
            total_chars=5,
        ),
    )

    branch = chat.fork(answer).chat_session

    user_copy, _ = chat.messages(branch)
    (new_file,) = user_copy.files or []
    new_id = new_file["id"]
    assert new_id != old_id
    copy = _copy_of(chat, branch, answer)
    (tool_call,) = copy.tool_calls
    assert tool_call.tool_call_arguments == {"file_id": new_id}
    assert tool_call.result.details.file_id == new_id
    assert tool_call.result.text == "File: notes.txt\n\nhello"
    first = min(copy.response_items, key=lambda item: item.step_index)
    assert first.message.tool_calls[0].arguments == {"file_id": new_id}


@pytest.mark.parametrize("status", [RunStatus.RUNNING, RunStatus.SUSPENDED])
def test_unfinished_response_is_a_failed_response_in_the_branch(
    status: RunStatus,
) -> None:
    chat = _Chat()
    chat.user("Long question")
    answer = chat.assistant("Response was terminated prior to completion.")
    answer.response_status = status
    call = ModelToolCall(id="call_1", name="lookup", arguments={})
    _saved_step(
        chat, answer, 0, calls=[call], generation_status=ExecutionStatus.RUNNING
    )
    pending = _saved_call(
        chat,
        answer,
        call,
        _TEXT_TOOL,
        content="",
        operation_status=ExecutionStatus.RUNNING,
    )
    pending.result = None
    # The paused execution state of the source response.
    chat.db.rows.append(
        ChatResponseCheckpoint(
            chat_message_id=answer.id, ownership_version=3, state={"version": 1}
        )
    )

    branch = chat.fork(answer).chat_session

    copy = _copy_of(chat, branch, answer)
    assert copy.response_status == RunStatus.ERROR
    assert copy.response_failure is not None
    assert copy.response_failure.kind == RunFailureKind.EXECUTION
    assert "branched" in copy.response_failure.message
    (item,) = copy.response_items
    assert item.generation_status == ExecutionStatus.ERROR
    (tool_call,) = copy.tool_calls
    assert tool_call.operation_status == ExecutionStatus.ERROR
    assert tool_call.result is None
    # A checkpoint is bound to the response it paused; the branch gets none.
    checkpoints = [r for r in chat.db.rows if isinstance(r, ChatResponseCheckpoint)]
    assert [checkpoint.chat_message_id for checkpoint in checkpoints] == [answer.id]
    # The source keeps its own state.
    assert answer.response_status == status


def test_response_saved_before_the_runtime_stays_a_legacy_response() -> None:
    chat = _Chat()
    chat.user("Old question")
    answer = chat.assistant(
        "Old answer", tool_calls=[chat.tool_call(_TEXT_TOOL, response="old output")]
    )

    branch = chat.fork(answer).chat_session

    copy = _copy_of(chat, branch, answer)
    assert copy.response_status is None
    assert copy.response_items == []
    (tool_call,) = copy.tool_calls
    assert tool_call.result is None
    assert tool_call.operation_status is None
    assert tool_call.tool_call_response == "old output"


def test_summary_cutoff_inside_a_response_follows_the_copy() -> None:
    chat = _Chat()
    question = chat.user("First question")
    answer = chat.assistant("First answer")
    answer.response_status = RunStatus.COMPLETE
    call = ModelToolCall(id="call_1", name="lookup", arguments={})
    _saved_step(chat, answer, 0, calls=[call])
    _saved_step(chat, answer, 1, text="First answer", is_answer=True)
    _saved_call(chat, answer, call, _TEXT_TOOL, content="found")
    chat.user("Second question")
    last = chat.assistant("Second answer")
    # The runtime cut the context after the tool result of the first answer.
    summary = ChatMessage(
        chat_session_id=chat.source.id,
        parent_message_id=last.id,
        message="Summary so far",
        token_count=3,
        message_type=MessageType.SUMMARY,
        last_summarized_message_id=f"{answer.id}:0:result:call_1",
    )
    chat.db.add(summary)

    branch = chat.fork(last, summary=summary).chat_session

    copies = {m.message: m for m in chat.messages(branch)}
    copied_summary = copies["Summary so far"]
    assert copied_summary.message_type == MessageType.SUMMARY
    assert copied_summary.parent_message_id == copies["Second answer"].id
    assert copied_summary.last_summarized_message_id == (
        f"{copies['First answer'].id}:0:result:call_1"
    )
    assert copies["First question"].id != question.id


def test_summary_whose_cutoff_is_not_copied_is_left_out() -> None:
    chat = _Chat()
    chat.user("First question")
    answer = chat.assistant("First answer")
    # The cutoff names a message that is not on the copied path.
    summary = ChatMessage(
        chat_session_id=chat.source.id,
        parent_message_id=answer.id,
        message="Summary so far",
        token_count=3,
        message_type=MessageType.SUMMARY,
        last_summarized_message_id="chat:987654",
    )
    chat.db.add(summary)

    branch = chat.fork(answer, summary=summary).chat_session

    assert [m.message for m in chat.messages(branch)] == [
        "First question",
        "First answer",
    ]


def test_child_agent_runs_are_copied_into_child_sessions_of_the_branch() -> None:
    chat = _Chat()
    chat.user("Research the market")
    first = chat.assistant("Here is the report.")
    first.response_status = RunStatus.COMPLETE
    delegate = ModelToolCall(id="call_agent", name="research_agent", arguments={})
    _saved_step(chat, first, 0, calls=[delegate])
    _saved_step(chat, first, 1, text="Here is the report.", is_answer=True)
    invoking = _saved_call(chat, first, delegate, _TEXT_TOOL, content="report")

    # The child agent is a chat session of its own, created by `first`.
    agent = ChatSession(
        user_id=chat.owner.id,
        spawned_by_message_id=first.id,
        agent_name="researcher",
        description="Researches a topic",
    )
    agent.deleted = False
    chat.db.add(agent)

    def child_run(
        instruction: str,
        output: str,
        invoked_by: ToolCall,
        previous: ChatMessage | None,
    ) -> ChatMessage:
        question = ChatMessage(
            chat_session_id=agent.id,
            parent_message_id=previous.id if previous is not None else None,
            invoking_tool_call_id=invoked_by.id,
            message=instruction,
            token_count=1,
            message_type=MessageType.USER,
        )
        chat.db.add(question)
        response = ChatMessage(
            chat_session_id=agent.id,
            parent_message_id=question.id,
            message=output,
            token_count=1,
            message_type=MessageType.ASSISTANT,
        )
        chat.db.add(response)
        response.response_status = RunStatus.COMPLETE
        search = ModelToolCall(id="call_search", name="search", arguments={})
        _saved_step(chat, response, 0, calls=[search])
        _saved_step(chat, response, 1, text=output, is_answer=True)
        _saved_call(
            chat,
            response,
            search,
            _TEXT_TOOL,
            content="hits",
            session=agent,
            parent=invoked_by,
        )
        return response

    first_run = child_run("Find sources", "Sources found", invoking, None)

    chat.user("Dig deeper")
    second = chat.assistant("Deeper report.")
    second.response_status = RunStatus.COMPLETE
    again = ModelToolCall(id="call_again", name="research_agent", arguments={})
    _saved_step(chat, second, 0, calls=[again])
    _saved_step(chat, second, 1, text="Deeper report.", is_answer=True)
    invoking_again = _saved_call(chat, second, again, _TEXT_TOOL, content="more")
    second_run = child_run("Find more", "More found", invoking_again, first_run)

    # A later turn, after the branch point, uses the agent once more.
    chat.user("And again")
    third = chat.assistant("Third report.")
    third.response_status = RunStatus.COMPLETE
    later = ModelToolCall(id="call_later", name="research_agent", arguments={})
    _saved_step(chat, third, 0, calls=[later])
    invoking_later = _saved_call(chat, third, later, _TEXT_TOOL, content="x")
    child_run("Find even more", "Not on the branch", invoking_later, second_run)

    branch = chat.fork(second).chat_session

    (new_agent,) = [
        row
        for row in chat.db.rows
        if isinstance(row, ChatSession)
        and row.spawned_by_message_id is not None
        and row.id != agent.id
    ]
    first_copy = _copy_of(chat, branch, first)
    second_copy = _copy_of(chat, branch, second)
    assert new_agent.spawned_by_message_id == first_copy.id
    assert new_agent.user_id == chat.owner.id
    assert (new_agent.agent_name, new_agent.description) == (
        "researcher",
        "Researches a topic",
    )

    child_rows = [
        row
        for row in chat.db.rows
        if isinstance(row, ChatMessage) and row.chat_session_id == new_agent.id
    ]
    # Two runs (instruction + response each); the one after the branch point
    # is not copied.
    assert [row.message for row in child_rows] == [
        "Find sources",
        "Sources found",
        "Find more",
        "More found",
    ]
    q1, r1, q2, r2 = child_rows
    (new_invoking,) = first_copy.tool_calls
    (new_invoking_again,) = second_copy.tool_calls
    assert q1.invoking_tool_call_id == new_invoking.id
    assert q1.parent_message_id is None
    assert (r1.parent_message_id, q1.latest_child_message_id) == (q1.id, r1.id)
    # The second run continues the first one, in the branch's own chain.
    assert q2.parent_message_id == r1.id
    assert q2.invoking_tool_call_id == new_invoking_again.id
    assert r1.response_status == RunStatus.COMPLETE

    r1_items = [
        row
        for row in chat.db.rows
        if isinstance(row, ChatResponseItem) and row.chat_message_id == r1.id
    ]
    assert sorted(item.id for item in r1_items) == [f"{r1.id}:0", f"{r1.id}:1"]
    (r1_call,) = [
        row
        for row in chat.db.rows
        if isinstance(row, ToolCall) and row.parent_chat_message_id == r1.id
    ]
    # A child's tool call lives in the child session and points at the call
    # that started the run.
    assert r1_call.chat_session_id == new_agent.id
    assert r1_call.parent_tool_call_id == new_invoking.id
    assert r1_call.result.id == f"{r1.id}:0:result:call_search"

    # The source agent keeps its three runs.
    assert (
        len(
            [
                row
                for row in chat.db.rows
                if isinstance(row, ChatMessage) and row.chat_session_id == agent.id
            ]
        )
        == 6
    )


# ---------------------------------------------------------------------------
# What upstream's pending-message and tool-selection work saves (#17663,
# #17675, #17678, #17817): a branch carries the conversation's part of it and
# leaves the source's pending work behind.
# ---------------------------------------------------------------------------


_INTEGRATION_ID = 7


def _restricted_selection() -> ToolOptions:
    """Upstream renamed the saved selection to tool options (#17794): tools
    and plugins of the agent, a preferred tool, and the search filters."""
    return ToolOptions(
        allowed=[
            CapabilityEntry(tool_id=_TEXT_TOOL),
            IntegrationEntry(integration_id=_INTEGRATION_ID, actions=["search"]),
        ],
        preferred=CapabilityEntry(tool_id=_TEXT_TOOL),
        internal_search_filters=BaseFilters(document_set=["Board papers"]),
    )


def test_branch_carries_the_saved_selection_and_the_accepted_input() -> None:
    chat = _Chat()
    chat.source.tool_options = _restricted_selection()
    chat.source.queue_paused_at = datetime.now(timezone.utc)

    version_id = uuid4()
    question = chat.user("Summarize the minutes @brief")
    question.mentions = [RecordedSkillMention(name="brief", version_id=version_id)]
    question.skill_messages = [
        PickedSkillMessage(
            version_id=version_id, content="<skill>Be brief.</skill>", token_count=4
        )
    ]
    answer = chat.assistant("Summary, with the risks.")
    answer.response_status = RunStatus.COMPLETE
    lookup = ModelToolCall(id="call_1", name="lookup", arguments={})
    _saved_step(chat, answer, 0, calls=[lookup])
    last_step = _saved_step(chat, answer, 1, text=answer.message, is_answer=True)
    # Sent while the response ran: upstream saves such a message only on the
    # generation that read it, never as a chat message row.
    sent_id = str(uuid4())
    last_step.inputs = [
        AcceptedChatInput(
            id=sent_id, source=InputSource.HUMAN, content="Also list the risks."
        )
    ]
    saved_call = _saved_call(chat, answer, lookup, _TEXT_TOOL, content="minutes")
    saved_call.display_name = "Team lookup"
    # Queued for the source chat, not accepted by any turn yet.
    chat.db.add(
        ChatInput(
            recipient_session_id=chat.source.id,
            message_id=str(uuid4()),
            source=InputSource.HUMAN,
            delivery=MessageDelivery.QUEUE,
            content="Then draft the reply.",
        )
    )

    branch = chat.fork(answer).chat_session

    # A branch of a restricted chat starts with the same tools and filters.
    assert branch.tool_options == _restricted_selection()
    assert branch.queue_paused_at is None

    question_copy = _copy_of(chat, branch, question)
    assert question_copy.mentions == question.mentions
    assert question_copy.skill_messages == question.skill_messages

    answer_copy = _copy_of(chat, branch, answer)
    first_item, last_item = sorted(
        answer_copy.response_items, key=lambda item: item.step_index
    )
    assert first_item.inputs == []
    (accepted,) = last_item.inputs
    assert (accepted.id, accepted.source, accepted.content) == (
        sent_id,
        InputSource.HUMAN,
        "Also list the risks.",
    )
    (call_copy,) = answer_copy.tool_calls
    assert call_copy.display_name == "Team lookup"

    # Upstream's reader, which replay and the next prompt use, returns the
    # sent message with the generation that read it.
    steps = read_response_steps(answer_copy)
    assert [message.text for message in steps[1].input_messages] == [
        "Also list the risks."
    ]

    # The queued message stays with the source: the branch has no pending work.
    assert [
        row.recipient_session_id for row in chat.db.rows if isinstance(row, ChatInput)
    ] == [chat.source.id]


def test_branch_on_the_default_agent_keeps_only_the_search_filters() -> None:
    chat = _Chat()
    chat.source.persona_id = 7
    chat.source.tool_options = _restricted_selection()
    chat.user("Hello")
    answer = chat.assistant("Hi.")

    # The owner lost access to the source's agent, so the branch uses the
    # default one. Its tools and plugins are another agent's; the filters
    # still apply.
    with patch("onyx.db.chat.user_can_access_persona", return_value=False):
        branch = chat.fork(answer).chat_session

    assert branch.persona_id != 7
    assert branch.tool_options == ToolOptions(
        internal_search_filters=BaseFilters(document_set=["Board papers"])
    )


def test_agent_result_input_names_the_copied_child_run() -> None:
    inputs = [
        AcceptedChatInput(
            id="result-1",
            source=InputSource.AGENT_RESULT,
            source_run_id="41",
            content="Background agent result",
        ),
        AcceptedChatInput(id="sent-1", source=InputSource.HUMAN, content="Thanks"),
    ]
    remap = _ForkFileRemap({})

    copied = _fork_accepted_inputs(inputs, remap, {41: 410})
    assert [accepted.id for accepted in copied] == ["result-1", "sent-1"]
    assert [accepted.source_run_id for accepted in copied] == ["410", None]

    # A child run that is not copied (yet) keeps its name; a response saved
    # without inputs copies as none.
    assert _fork_accepted_inputs(inputs, remap, {})[0].source_run_id == "41"
    assert _fork_accepted_inputs(None, remap, {41: 410}) == []


# ---------------------------------------------------------------------------
# What upstream's published files (#18093) and agent questions (#18008) save.
# ---------------------------------------------------------------------------


_REPORT_PATH = "/workspace/sessions/abc/report.pdf"


def _published_file(
    chat: _Chat,
    artifact_chat: ChatSession | None,
    content: bytes,
    *,
    path: str = _REPORT_PATH,
    version: int = 1,
    thumbnail: bytes | None = None,
) -> str:
    """A file that `publish_files` saved, as `save_chat_artifact` stores one
    (upstream #18262): a plain UUID id, no stamp, and a version of the
    artifact at `path` of `artifact_chat`, with a thumbnail if given.
    `artifact_chat=None` leaves the version out: nobody can read that file."""
    file_id = chat.store.save_file(
        content=BytesIO(content),
        display_name="report.pdf",
        file_origin=FileOrigin.CHAT_ARTIFACT,
        file_type="application/pdf",
    )
    if artifact_chat is None:
        return file_id
    artifact = next(
        (
            row
            for row in chat.db.rows
            if isinstance(row, ChatArtifact)
            and row.chat_session_id == artifact_chat.id
            and row.path == path
        ),
        None,
    )
    published_at = datetime(2026, 11, 21, 9, version, tzinfo=timezone.utc)
    if artifact is None:
        artifact = ChatArtifact(
            id=uuid4(),
            chat_session_id=artifact_chat.id,
            user_id=artifact_chat.user_id,
            path=path,
            created_at=published_at,
            updated_at=published_at,
        )
        chat.db.rows.append(artifact)
    artifact.updated_at = published_at
    chat.db.rows.append(
        ChatArtifactVersion(
            artifact_id=artifact.id,
            version=version,
            file_id=file_id,
            title="Q3 report",
            thumbnail_file_id=(
                chat.store.save_file(
                    content=BytesIO(thumbnail),
                    display_name="report.pdf thumbnail",
                    file_origin=FileOrigin.CHAT_ARTIFACT_THUMBNAIL,
                    file_type="image/jpeg",
                )
                if thumbnail is not None
                else None
            ),
            created_at=published_at,
        )
    )
    return file_id


def _artifacts_of(chat: _Chat, session: ChatSession) -> list[ChatArtifact]:
    return [
        row
        for row in chat.db.rows
        if isinstance(row, ChatArtifact) and row.chat_session_id == session.id
    ]


def _versions_of(chat: _Chat, artifact: ChatArtifact) -> list[ChatArtifactVersion]:
    return sorted(
        (
            row
            for row in chat.db.rows
            if isinstance(row, ChatArtifactVersion) and row.artifact_id == artifact.id
        ),
        key=lambda row: row.version,
    )


def _version_of_file(chat: _Chat, file_id: str) -> ChatArtifactVersion:
    (version,) = [
        row
        for row in chat.db.rows
        if isinstance(row, ChatArtifactVersion) and row.file_id == file_id
    ]
    return version


def _published(
    chat: _Chat, file_id: str, *, with_artifact: bool = True
) -> PublishedFile:
    """The saved details of a published file, as `save_chat_artifact` returns
    them for the file's version."""
    version = _version_of_file(chat, file_id) if with_artifact else None
    return PublishedFile(
        file_id=file_id,
        artifact_id=version.artifact_id if version is not None else None,
        version=version.version if version is not None else None,
        name="report.pdf",
        title="Q3 report",
        path=_REPORT_PATH,
        size=4,
        mime_type="application/pdf",
        thumbnail_file_id=version.thumbnail_file_id if version is not None else None,
    )


def test_published_file_gets_a_copy_that_belongs_to_the_branch() -> None:
    chat = _Chat()
    published_id = _published_file(chat, chat.source, b"%PDF", thumbnail=b"jpeg")
    source_version = _version_of_file(chat, published_id)
    thumbnail_id = source_version.thumbnail_file_id
    assert thumbnail_id is not None
    (source_artifact,) = _artifacts_of(chat, chat.source)
    descriptor: FileDescriptor = {
        "id": published_id,
        "type": ChatFileType.DOC,
        "name": "report.pdf",
    }
    chat.user("Write the report")
    answer = chat.assistant("Here it is.", files=[descriptor])
    answer.response_status = RunStatus.COMPLETE
    publish = ModelToolCall(id="call_publish", name="publish_files", arguments={})
    _saved_step(chat, answer, 0, calls=[publish])
    _saved_step(chat, answer, 1, text="Here it is.", is_answer=True)
    source_details = PublishedFiles(files=[_published(chat, published_id)])
    _saved_call(
        chat,
        answer,
        publish,
        None,
        content=f"- {_REPORT_PATH}: version 1, file ID {published_id}, 4 bytes",
        details=source_details.model_copy(deep=True),
    )

    branch = chat.fork(answer).chat_session

    # The branch has its own artifact at the same path, owned by the branch's
    # owner, with the same version number and its own file and thumbnail.
    (artifact,) = _artifacts_of(chat, branch)
    assert artifact.id != source_artifact.id
    assert (artifact.path, artifact.user_id) == (_REPORT_PATH, chat.owner.id)
    assert (artifact.created_at, artifact.updated_at) == (
        source_artifact.created_at,
        source_artifact.updated_at,
    )
    (version,) = _versions_of(chat, artifact)
    new_id = version.file_id
    new_thumbnail_id = version.thumbnail_file_id
    assert new_thumbnail_id is not None
    assert (version.version, version.title) == (1, "Q3 report")
    assert version.created_at == source_version.created_at
    assert {new_id, new_thumbnail_id}.isdisjoint({published_id, thumbnail_id})
    # A plain id and no stamp, as upstream saves a published file: the chat
    # reaches it through the artifact.
    assert UUID(new_id)
    record = chat.store.read_file_record(new_id)
    assert record.file_origin == FileOrigin.CHAT_ARTIFACT
    assert record.file_metadata is None
    assert chat.store.blobs[new_id] == b"%PDF"
    thumbnail_record = chat.store.read_file_record(new_thumbnail_id)
    assert thumbnail_record.file_origin == FileOrigin.CHAT_ARTIFACT_THUMBNAIL
    assert chat.store.blobs[new_thumbnail_id] == b"jpeg"

    # The message lists the copy, the card of the call downloads it and names
    # the branch's artifact, and the result text gives the model the copy's
    # id (it passes that id to artifacts_download).
    copy = _copy_of(chat, branch, answer)
    assert copy.files == [{**descriptor, "id": new_id}]
    (call_copy,) = copy.tool_calls
    assert call_copy.result.details == PublishedFiles(files=[_published(chat, new_id)])
    (copied_file,) = call_copy.result.details.files
    assert (copied_file.artifact_id, copied_file.version) == (artifact.id, 1)
    assert copied_file.thumbnail_file_id == new_thumbnail_id
    assert call_copy.result.content == (
        f"- {_REPORT_PATH}: version 1, file ID {new_id}, 4 bytes"
    )
    # The source keeps its own file, version and details.
    assert _saved_call_result(answer).details == source_details
    assert published_id in _saved_call_result(answer).content
    assert _versions_of(chat, source_artifact) == [source_version]
    assert answer.files == [descriptor]

    # Access follows the artifact's chat: the owner of the branch reads the
    # copy and its thumbnail, a reader of neither chat does not.
    for file_id in (new_id, new_thumbnail_id):
        assert chat.can_read(chat.owner, file_id)
        assert not chat.can_read(chat.reader, file_id)

    # Each chat deletes only its own published file and thumbnail.
    chat.hard_delete(chat.source)
    assert {published_id, thumbnail_id}.isdisjoint(chat.stored())
    assert {new_id, new_thumbnail_id} <= chat.stored()
    assert _versions_of(chat, artifact) == [version]
    chat.hard_delete(branch)
    assert {new_id, new_thumbnail_id}.isdisjoint(chat.stored())


def test_published_copy_keeps_its_name_and_reason_and_is_indexed_again() -> None:
    """The artifact columns of upstream #18427-#18439 and #18567: a rename's
    name and a version's reason stay with the copy, the branch's artifact is
    a search document of its own (PENDING for the indexing beat), and the
    preview PDF, which is unique per version, is not shared. The result text
    of a publish (`ArtifactPublished` JSON since #18676) names the branch's
    file and artifact."""
    chat = _Chat()
    published_id = _published_file(chat, chat.source, b"%PDF")
    source_version = _version_of_file(chat, published_id)
    (source_artifact,) = _artifacts_of(chat, chat.source)
    source_artifact.name = "Q3 board report.pdf"
    source_artifact.index_status = ChatArtifactIndexStatus.INDEXED
    source_artifact.index_attempts = 2
    source_version.version_reason = "Fixed the totals"
    source_version.preview_file_id = chat.store.save_file(
        content=BytesIO(b"%PDF preview"),
        display_name="report.pdf preview",
        file_origin=FileOrigin.CHAT_FILE_PREVIEW,
        file_type="application/pdf",
    )
    chat.user("Write the report")
    answer = chat.assistant("Here it is.")
    answer.response_status = RunStatus.COMPLETE
    publish = ModelToolCall(id="call_publish", name="create_library_file", arguments={})
    _saved_step(chat, answer, 0, calls=[publish])
    _saved_step(chat, answer, 1, text="Here it is.", is_answer=True)
    source_details = PublishedFiles(files=[_published(chat, published_id)])
    _saved_call(
        chat,
        answer,
        publish,
        None,
        content=ArtifactPublished.of(source_details.files).model_dump_json(),
        details=source_details.model_copy(deep=True),
    )

    branch = chat.fork(answer).chat_session

    (artifact,) = _artifacts_of(chat, branch)
    (version,) = _versions_of(chat, artifact)
    assert artifact.name == "Q3 board report.pdf"
    assert (artifact.index_status, artifact.index_attempts) == (
        ChatArtifactIndexStatus.PENDING,
        0,
    )
    assert version.version_reason == "Fixed the totals"
    assert version.preview_file_id is None
    assert source_version.preview_file_id in chat.stored()

    (call_copy,) = _copy_of(chat, branch, answer).tool_calls
    told = ArtifactPublished.model_validate_json(call_copy.result.content)
    (told_file,) = told.files
    assert (told_file.library_file_id, told_file.file_id) == (
        artifact.id,
        version.file_id,
    )
    assert str(source_artifact.id) not in call_copy.result.content
    assert published_id not in call_copy.result.content
    # The source's result still names the source's artifact.
    assert str(source_artifact.id) in _saved_call_result(answer).content


def test_reader_of_a_public_branch_reads_its_published_copy_only() -> None:
    chat = _Chat()
    published_id = _published_file(chat, chat.source, b"%PDF")
    chat.user("Publish")
    answer = chat.assistant("Done.")
    answer.response_status = RunStatus.COMPLETE
    publish = ModelToolCall(id="call_publish", name="publish_files", arguments={})
    _saved_step(chat, answer, 0, calls=[publish])
    _saved_call(
        chat,
        answer,
        publish,
        None,
        content="Published",
        details=PublishedFiles(files=[_published(chat, published_id)]),
    )

    branch = chat.fork(answer, branch_status=PUBLIC).chat_session

    (artifact,) = _artifacts_of(chat, branch)
    (version,) = _versions_of(chat, artifact)
    # Sharing the branch shares the branch's copy, never the source's file.
    assert chat.can_read(chat.reader, version.file_id)
    assert not chat.can_read(chat.reader, published_id)


def test_only_the_published_versions_on_the_path_are_copied() -> None:
    chat = _Chat()
    first_id = _published_file(chat, chat.source, b"v1", version=1)
    chat.user("Publish")
    first = chat.assistant("Done.")
    first.response_status = RunStatus.COMPLETE
    publish = ModelToolCall(id="call_publish", name="publish_files", arguments={})
    _saved_step(chat, first, 0, calls=[publish])
    _saved_call(
        chat,
        first,
        publish,
        None,
        content="Published",
        details=PublishedFiles(files=[_published(chat, first_id)]),
    )
    # Published again after the branch point, and another path as well.
    second_id = _published_file(chat, chat.source, b"v2", version=2)
    other_id = _published_file(chat, chat.source, b"x", path="/workspace/other.pdf")
    chat.user("Publish again")
    second = chat.assistant("Done again.")
    second.response_status = RunStatus.COMPLETE
    again = ModelToolCall(id="call_again", name="publish_files", arguments={})
    _saved_step(chat, second, 0, calls=[again])
    _saved_call(
        chat,
        second,
        again,
        None,
        content="Published",
        details=PublishedFiles(
            files=[_published(chat, second_id), _published(chat, other_id)]
        ),
    )

    branch = chat.fork(first).chat_session

    # The branch's file list is what its own history published.
    (artifact,) = _artifacts_of(chat, branch)
    (version,) = _versions_of(chat, artifact)
    assert (artifact.path, version.version) == (_REPORT_PATH, 1)
    assert chat.store.blobs[version.file_id] == b"v1"

    # Branching at the later answer carries both versions of the first
    # artifact, with their numbers, and the second artifact.
    later = chat.fork(second).chat_session
    by_path = {row.path: row for row in _artifacts_of(chat, later)}
    assert set(by_path) == {_REPORT_PATH, "/workspace/other.pdf"}
    report_versions = _versions_of(chat, by_path[_REPORT_PATH])
    assert [row.version for row in report_versions] == [1, 2]
    assert [chat.store.blobs[row.file_id] for row in report_versions] == [b"v1", b"v2"]
    # No copy shares a blob with the source or with the other branch.
    copies = [row.file_id for row in report_versions] + [version.file_id]
    assert len(set(copies) | {first_id, second_id}) == 5


def test_published_file_without_an_artifact_gets_no_copy() -> None:
    chat = _Chat()
    published_id = _published_file(chat, chat.source, b"one")
    orphan_id = _published_file(chat, None, b"two")
    chat.user("Publish both")
    answer = chat.assistant("Done.")
    answer.response_status = RunStatus.COMPLETE
    publish = ModelToolCall(id="call_publish", name="publish_files", arguments={})
    _saved_step(chat, answer, 0, calls=[publish])
    _saved_step(chat, answer, 1, text="Done.", is_answer=True)
    _saved_call(
        chat,
        answer,
        publish,
        None,
        content="Published",
        details=PublishedFiles(
            files=[
                _published(chat, published_id),
                _published(chat, orphan_id, with_artifact=False),
            ]
        ),
    )

    branch = chat.fork(answer).chat_session

    # A published file that is no version of an artifact, and has no stamp,
    # is read by nobody (the legacy rule is for generated images only), so
    # the branch gets no file to read either.
    (artifact,) = _artifacts_of(chat, branch)
    (version,) = _versions_of(chat, artifact)
    assert chat.store.blobs[version.file_id] == b"one"
    (call_copy,) = _copy_of(chat, branch, answer).tool_calls
    assert call_copy.result.details == PublishedFiles(
        files=[
            _published(chat, version.file_id),
            _published(chat, orphan_id, with_artifact=False),
        ]
    )
    assert not chat.can_read(chat.owner, orphan_id)


def test_published_file_of_another_chat_is_not_copied() -> None:
    chat = _Chat()
    other_chat = chat.session(chat.owner.id)
    foreign_id = _published_file(chat, other_chat, b"theirs")
    chat.user("Show me that file")
    answer = chat.assistant(f"[report]({build_frontend_file_url(foreign_id)})")

    branch = chat.fork(answer).chat_session

    # The source only names the file, so the branch does too.
    assert _artifacts_of(chat, branch) == []
    assert _copy_of(chat, branch, answer).message == answer.message


def test_legacy_published_file_with_a_stamp_keeps_working() -> None:
    """A file published before the artifact tables (upstream #18093): the
    chat's stamp, no artifact. Upstream reads it only through a saved message
    that lists it; the branch's copy is listed by the branch's message."""
    chat = _Chat()
    legacy_id = chat.store.save_file(
        content=BytesIO(b"old"),
        display_name="report.pdf",
        file_origin=FileOrigin.CHAT_ARTIFACT,
        file_type="application/pdf",
        file_metadata=chat_image_gen_metadata(chat.source.id),
    )
    descriptor: FileDescriptor = {
        "id": legacy_id,
        "type": ChatFileType.DOC,
        "name": "report.pdf",
    }
    chat.user("Write the report")
    answer = chat.assistant("Here it is.", files=[descriptor])
    answer.response_status = RunStatus.COMPLETE
    publish = ModelToolCall(id="call_publish", name="publish_files", arguments={})
    _saved_step(chat, answer, 0, calls=[publish])
    _saved_call(
        chat,
        answer,
        publish,
        None,
        content="Published",
        details=PublishedFiles(
            files=[_published(chat, legacy_id, with_artifact=False)]
        ),
    )

    branch = chat.fork(answer).chat_session

    copy = _copy_of(chat, branch, answer)
    assert copy.files is not None
    (copied,) = copy.files
    new_id = copied["id"]
    assert new_id != legacy_id
    assert chat.store.blobs[new_id] == b"old"
    # The stamp follows the copy; there is still no artifact.
    assert chat.store.read_file_record(new_id).file_metadata == (
        chat_image_gen_metadata(branch.id)
    )
    assert _artifacts_of(chat, branch) == []
    (call_copy,) = copy.tool_calls
    assert call_copy.result.details == PublishedFiles(
        files=[_published(chat, new_id, with_artifact=False)]
    )
    chat.hard_delete(chat.source)
    assert new_id in chat.stored()


def _question_request(
    chat: _Chat, response: ChatMessage, tool_call_id: str, answered: bool
) -> QuestionRequest:
    asked_at = datetime(2026, 11, 20, 9, 0, tzinfo=timezone.utc)
    row = QuestionRequest(
        id=uuid4(),
        chat_session_id=chat.source.id,
        chat_message_id=response.id,
        tool_call_id=tool_call_id,
        questions=[
            {
                "id": "city",
                "header": "City",
                "question": "Which city hosts the offsite?",
                "options": [
                    {"label": "Lisbon", "description": "Warm in March."},
                    {"label": "Oslo", "description": "Close to the office."},
                ],
            }
        ],
        answers=(
            [{"question_id": "city", "option_labels": ["Lisbon"], "user_note": None}]
            if answered
            else None
        ),
        message=None,
        outcome=QuestionOutcome.ANSWERED if answered else None,
        answered_via=QuestionAnsweredVia.CARD if answered else None,
        created_at=asked_at,
        resolved_at=asked_at + timedelta(minutes=2) if answered else None,
    )
    chat.db.add(row)
    return row


def _questions_of(chat: _Chat, session: ChatSession) -> list[QuestionRequest]:
    return [
        row
        for row in chat.db.rows
        if isinstance(row, QuestionRequest) and row.chat_session_id == session.id
    ]


def test_answered_question_is_copied_with_its_answer() -> None:
    chat = _Chat()
    chat.user("Plan the offsite")
    answer = chat.assistant("Booked Lisbon.")
    answer.response_status = RunStatus.COMPLETE
    ask = ModelToolCall(id="call_ask", name="ask_user_question", arguments={})
    _saved_step(chat, answer, 0, calls=[ask])
    _saved_step(chat, answer, 1, text="Booked Lisbon.", is_answer=True)
    _saved_call(
        chat,
        answer,
        ask,
        None,
        content="city: Lisbon",
        details=QuestionToolDetails(
            outcome=QuestionOutcome.ANSWERED,
            answered_via=QuestionAnsweredVia.CARD,
            answers=[ToolQuestionAnswer(question_id="city", option_labels=["Lisbon"])],
        ),
    )
    asked = _question_request(chat, answer, "call_ask", answered=True)

    branch = chat.fork(answer).chat_session

    # The card of a saved response is built from this row, at the call that
    # asked: without the copy the branch shows no question and no answer.
    (copy,) = _questions_of(chat, branch)
    answer_copy = _copy_of(chat, branch, answer)
    assert copy.id != asked.id
    assert copy.chat_message_id == answer_copy.id
    assert copy.tool_call_id == "call_ask"
    assert [call.tool_call_id for call in answer_copy.tool_calls] == ["call_ask"]
    assert (copy.questions, copy.answers) == (asked.questions, asked.answers)
    assert (copy.outcome, copy.answered_via) == (
        QuestionOutcome.ANSWERED,
        QuestionAnsweredVia.CARD,
    )
    assert (copy.created_at, copy.resolved_at) == (asked.created_at, asked.resolved_at)
    # Upstream's reader of saved questions accepts the copy.
    saved = SavedToolQuestion.model_validate(copy)
    assert saved.answers is not None and saved.answers[0].option_labels == ["Lisbon"]
    # The source keeps its own row.
    assert _questions_of(chat, chat.source) == [asked]


def test_question_that_still_waits_is_not_copied() -> None:
    chat = _Chat()
    chat.user("Plan the offsite")
    answer = chat.assistant("")
    answer.response_status = RunStatus.SUSPENDED
    ask = ModelToolCall(id="call_ask", name="ask_user_question", arguments={})
    _saved_step(chat, answer, 0, calls=[ask])
    _question_request(chat, answer, "call_ask", answered=False)

    branch = chat.fork(answer).chat_session

    # Nothing in the branch could answer it, and a waiting question refuses
    # every send in its chat. The response is a failed one in the branch.
    assert _questions_of(chat, branch) == []
    assert _copy_of(chat, branch, answer).response_status == RunStatus.ERROR
