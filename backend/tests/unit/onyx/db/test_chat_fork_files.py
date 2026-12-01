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
"""

import json
from collections.abc import Iterator
from contextlib import contextmanager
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
from sqlalchemy.sql.selectable import CTE

from onyx.access.access import _user_can_access_chat_image_gen_file
from onyx.configs.constants import FileOrigin, MessageType
from onyx.db import chat as chat_db
from onyx.db.chat import (
    ForkResult,
    _copied_descriptors,
    _delete_copied_files,
    delete_messages_and_files_from_chat_session,
    fork_chat_session,
)
from onyx.db.enums import ChatSessionSharedStatus
from onyx.db.file_record import FileRecordNotFoundError
from onyx.db.models import (
    ChatMessage,
    ChatSession,
    FileRecord,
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
from onyx.tools.constants import (
    FILE_READER_TOOL_ID,
    IMAGE_GENERATION_TOOL_ID,
    PYTHON_TOOL_ID,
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

    def _select(self, stmt: Any) -> list[tuple[Any, ...]]:
        columns = stmt.column_descriptions
        entity = columns[0]["entity"]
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
            patch(
                "onyx.chat.compression.find_summary_for_branch", return_value=summary
            ),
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
        return _user_can_access_chat_image_gen_file(
            self.store.read_file_record(file_id).file_metadata,
            user,  # ty: ignore[invalid-argument-type]
            self.db,  # ty: ignore[invalid-argument-type]
        )

    def hard_delete(self, session: ChatSession) -> None:
        with (
            patch("onyx.db.chat.get_default_file_store", return_value=self.store),
            patch("onyx.db.chat.delete_orphaned_search_docs"),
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

    # A deleted branch does not share its copy. The owner still reads it.
    branch.deleted = True
    assert not chat.can_read(chat.reader, new_id)
    assert chat.can_read(chat.owner, new_id)
    branch.deleted = False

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
