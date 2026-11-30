"""File copies made while forking a chat.

- Blob copies are cleaned up even when a copy fails part-way (raw blob saved,
  plaintext companion not).
- Generated files (`CHAT_IMAGE_GEN`: generated images and code-interpreter
  outputs) are readable only through their stamped chat session. A branch gets
  its own copies, stamped with the branch, so it stays readable when it is shared
  alone or when the source is deleted, and it never widens access to a file.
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

from onyx.access.access import _user_can_access_chat_image_gen_file
from onyx.configs.constants import FileOrigin, MessageType
from onyx.db.chat import (
    _copied_descriptors,
    _copy_fork_path,
    _delete_copied_files,
    delete_messages_and_files_from_chat_session,
)
from onyx.db.enums import ChatSessionSharedStatus
from onyx.db.file_record import FileRecordNotFoundError
from onyx.db.models import ChatMessage, ChatSession, ToolCall
from onyx.file_store.models import ChatFileType, FileDescriptor
from onyx.file_store.utils import (
    build_frontend_file_url,
    build_full_frontend_file_url,
    chat_image_gen_metadata,
    plaintext_file_name_for_id,
)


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


class _FakeFileStore:
    """In-memory file store: records and blobs by file id."""

    def __init__(self) -> None:
        self.records: dict[str, SimpleNamespace] = {}
        self.blobs: dict[str, bytes] = {}

    def seed(
        self,
        content: bytes,
        file_metadata: dict[str, Any] | None,
        file_origin: FileOrigin = FileOrigin.CHAT_IMAGE_GEN,
    ) -> str:
        return self.save_file(
            content=BytesIO(content),
            display_name="generated",
            file_origin=file_origin,
            file_type="image/png",
            file_metadata=file_metadata,
        )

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
        self.records[file_id] = SimpleNamespace(
            file_id=file_id,
            display_name=display_name,
            file_origin=file_origin,
            file_type=file_type,
            file_metadata=file_metadata,
        )
        self.blobs[file_id] = content.read()
        return file_id

    def read_file_record(self, file_id: str) -> SimpleNamespace:
        if file_id not in self.records:
            raise FileRecordNotFoundError(file_id)
        return self.records[file_id]

    @contextmanager
    def read_file(
        self,
        file_id: str,
        mode: str | None = None,  # noqa: ARG002
        use_tempfile: bool = False,  # noqa: ARG002
    ) -> Iterator[IO[bytes]]:
        yield BytesIO(self.blobs[file_id])

    def has_file(self, file_id: str, file_origin: FileOrigin, file_type: str) -> bool:
        record = self.records.get(file_id)
        return (
            record is not None
            and record.file_origin == file_origin
            and record.file_type == file_type
        )

    def delete_file(self, file_id: str, error_on_missing: bool = True) -> None:
        if file_id not in self.records and error_on_missing:
            raise FileRecordNotFoundError(file_id)
        self.records.pop(file_id, None)
        self.blobs.pop(file_id, None)


class _FakeDb:
    """The part of a `Session` that the fork copy and the generated-file access
    check use. `execute` answers the access check's session lookup."""

    def __init__(self) -> None:
        self.sessions: dict[UUID, ChatSession] = {}
        self.added: list[Any] = []
        self._next_id = 1000

    def add_session(
        self,
        user_id: UUID,
        shared_status: ChatSessionSharedStatus = ChatSessionSharedStatus.PRIVATE,
    ) -> ChatSession:
        session = ChatSession(
            id=uuid4(), user_id=user_id, shared_status=shared_status, deleted=False
        )
        self.sessions[session.id] = session
        return session

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    def flush(self) -> None:
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = self._next_id
                self._next_id += 1

    def get(self, model: type, key: UUID) -> ChatSession | None:
        assert model is ChatSession
        return self.sessions.get(key)

    def execute(self, stmt: Any) -> MagicMock:
        # `_user_can_access_chat_image_gen_file`: one session id and one user id.
        uuids = [v for v in stmt.compile().params.values() if isinstance(v, UUID)]
        session = next((self.sessions[v] for v in uuids if v in self.sessions), None)
        readable = session is not None and (
            session.user_id in uuids
            or (
                session.shared_status == ChatSessionSharedStatus.PUBLIC
                and not session.deleted
            )
        )
        return MagicMock(first=MagicMock(return_value=(1,) if readable else None))


class _Fork:
    """A source chat owned by `owner`, and its branch."""

    def __init__(
        self,
        source_status: ChatSessionSharedStatus = ChatSessionSharedStatus.PRIVATE,
        branch_status: ChatSessionSharedStatus = ChatSessionSharedStatus.PRIVATE,
    ) -> None:
        self.owner = SimpleNamespace(id=uuid4())
        self.reader = SimpleNamespace(id=uuid4())
        self.db = _FakeDb()
        self.store = _FakeFileStore()
        self.source = self.db.add_session(self.owner.id, source_status)
        self.branch = self.db.add_session(self.owner.id, branch_status)
        self.file_map: dict[str, str] = {}
        self._next_source_id = 1

    def source_message(
        self,
        message: str,
        tool_calls: list[ToolCall],
        files: list[FileDescriptor] | None = None,
    ) -> ChatMessage:
        src = ChatMessage(
            id=self._next_source_id,
            chat_session_id=self.source.id,
            message=message,
            token_count=1,
            message_type=MessageType.ASSISTANT,
            files=files,
        )
        self._next_source_id += 1
        src.tool_calls = tool_calls
        return src

    def tool_call(
        self,
        response: str,
        generated_images: list[dict] | None = None,
        arguments: dict[str, Any] | None = None,
        parent_tool_call_id: int | None = None,
    ) -> ToolCall:
        tool_call = ToolCall(
            id=self._next_source_id,
            chat_session_id=self.source.id,
            parent_tool_call_id=parent_tool_call_id,
            turn_number=0,
            tab_index=0,
            tool_id=1,
            tool_call_id=f"call_{self._next_source_id}",
            tool_call_arguments=arguments or {},
            tool_call_response=response,
            tool_call_tokens=1,
            generated_images=generated_images,
        )
        self._next_source_id += 1
        return tool_call

    def copy(
        self,
        path: list[ChatMessage],
        children_by_parent: dict[int, list[ToolCall]] | None = None,
    ) -> None:
        root = ChatMessage(
            id=999,
            chat_session_id=self.branch.id,
            message="",
            token_count=0,
            message_type=MessageType.SYSTEM,
        )
        with patch(
            "onyx.db.chat.get_filerecord_by_file_id_optional",
            side_effect=lambda file_id, db_session: self.store.records.get(file_id),  # noqa: ARG005
        ):
            _copy_fork_path(
                db_session=self.db,  # ty: ignore[invalid-argument-type]
                file_store=self.store,  # ty: ignore[invalid-argument-type]
                file_map=self.file_map,
                user=self.owner,  # ty: ignore[invalid-argument-type]
                path=path,
                summary=None,
                new_session_id=self.branch.id,
                root=root,
                children_by_parent=children_by_parent or {},
            )

    def branch_messages(self) -> list[ChatMessage]:
        return [
            obj
            for obj in self.db.added
            if isinstance(obj, ChatMessage) and obj.chat_session_id == self.branch.id
        ]

    def branch_tool_calls(self) -> list[ToolCall]:
        return [
            obj
            for obj in self.db.added
            if isinstance(obj, ToolCall) and obj.chat_session_id == self.branch.id
        ]

    def can_read(self, user: SimpleNamespace, file_id: str) -> bool:
        return _user_can_access_chat_image_gen_file(
            self.store.records[file_id].file_metadata,
            user,  # ty: ignore[invalid-argument-type]
            self.db,  # ty: ignore[invalid-argument-type]
        )


def _image(file_id: str) -> dict[str, Any]:
    return {
        "file_id": file_id,
        "url": build_frontend_file_url(file_id),
        "revised_prompt": "a cat",
        "shape": "square",
    }


def _image_message(fork: _Fork, image_id: str) -> ChatMessage:
    return fork.source_message(
        message=f"![cat]({build_frontend_file_url(image_id)})",
        tool_calls=[
            fork.tool_call(
                response=json.dumps([{"file_id": image_id, "revised_prompt": "a cat"}]),
                generated_images=[_image(image_id)],
            )
        ],
    )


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


def test_legacy_unstamped_output_copy_is_stamped_with_the_branch() -> None:
    fork = _Fork()
    old_id = fork.store.seed(b"a,b", file_metadata=None)
    cited: FileDescriptor = {
        "id": old_id,
        "type": ChatFileType.TABULAR,
        "name": "out.csv",
    }
    src = fork.source_message(
        message=f"[out.csv]({build_full_frontend_file_url(old_id)})",
        tool_calls=[fork.tool_call(response=_python_response(old_id))],
        files=[cited],
    )

    fork.copy([src])

    # One copy, although the tool call and the message both point at the file.
    assert list(fork.file_map) == [old_id]
    new_id = fork.file_map[old_id]
    copy = fork.store.records[new_id]
    assert copy.file_origin == FileOrigin.CHAT_IMAGE_GEN
    assert copy.file_metadata == chat_image_gen_metadata(fork.branch.id)
    assert fork.store.blobs[new_id] == b"a,b"
    # The source row is not changed.
    assert fork.store.records[old_id].file_metadata is None

    (message,) = fork.branch_messages()
    assert message.files == [{**cited, "id": new_id}]
    assert new_id in message.message and old_id not in message.message
    (tool_call,) = fork.branch_tool_calls()
    assert tool_call.tool_call_response == _python_response(new_id)

    # Before the copy was stamped, the legacy rule let every user read it.
    assert fork.can_read(fork.owner, new_id)
    assert not fork.can_read(fork.reader, new_id)


def test_uncited_code_interpreter_output_is_copied_for_replay() -> None:
    fork = _Fork()
    old_id = fork.store.seed(b"a,b", chat_image_gen_metadata(fork.source.id))
    src = fork.source_message(
        message="Done.",
        tool_calls=[fork.tool_call(response=_python_response(old_id))],
    )

    fork.copy([src])

    new_id = fork.file_map[old_id]
    assert fork.store.records[new_id].file_metadata == chat_image_gen_metadata(
        fork.branch.id
    )
    (tool_call,) = fork.branch_tool_calls()
    assert tool_call.tool_call_response == _python_response(new_id)


def test_stamped_image_is_copied_once_and_remapped() -> None:
    fork = _Fork()
    old_id = fork.store.seed(b"png", chat_image_gen_metadata(fork.source.id))
    first = _image_message(fork, old_id)
    # A later edit names the first image as its reference; a nested call
    # points at the same image.
    edit = fork.tool_call(
        response="[]", arguments={"reference_image_file_ids": [old_id]}
    )
    nested = fork.tool_call(
        response="[]",
        generated_images=[_image(old_id)],
        parent_tool_call_id=edit.id,
    )
    second = fork.source_message(message="Edited.", tool_calls=[edit])

    fork.copy([first, second], children_by_parent={edit.id: [nested]})

    assert list(fork.file_map) == [old_id]
    new_id = fork.file_map[old_id]
    assert new_id != old_id
    assert fork.store.blobs[new_id] == b"png"
    assert fork.store.records[new_id].file_metadata == chat_image_gen_metadata(
        fork.branch.id
    )
    assert fork.store.records[old_id].file_metadata == chat_image_gen_metadata(
        fork.source.id
    )

    image_call, edit_call, nested_call = fork.branch_tool_calls()
    assert image_call.generated_images == [_image(new_id)]
    assert json.loads(image_call.tool_call_response) == [
        {"file_id": new_id, "revised_prompt": "a cat"}
    ]
    assert edit_call.tool_call_arguments == {"reference_image_file_ids": [new_id]}
    assert nested_call.generated_images == [_image(new_id)]
    assert fork.branch_messages()[0].message == (
        f"![cat]({build_frontend_file_url(new_id)})"
    )

    # The source rows still point at the source file.
    assert [tc.generated_images for tc in first.tool_calls or []] == [
        [_image(old_id)]
    ]
    assert edit.tool_call_arguments == {"reference_image_file_ids": [old_id]}


def test_reader_of_a_public_branch_reads_the_copy_not_the_private_source_file() -> None:
    fork = _Fork(branch_status=ChatSessionSharedStatus.PUBLIC)
    old_id = fork.store.seed(b"png", chat_image_gen_metadata(fork.source.id))

    fork.copy([_image_message(fork, old_id)])

    new_id = fork.file_map[old_id]
    assert fork.can_read(fork.reader, new_id)
    assert not fork.can_read(fork.reader, old_id)
    assert fork.can_read(fork.owner, new_id)

    # Hard delete of the source removes the session that authorizes its file.
    del fork.db.sessions[fork.source.id]
    assert not fork.can_read(fork.owner, old_id)
    assert fork.can_read(fork.owner, new_id)
    assert fork.can_read(fork.reader, new_id)


def test_non_reader_cannot_read_the_copy_in_a_private_branch() -> None:
    # The source is public: its stamp on the copy would open the private branch.
    fork = _Fork(source_status=ChatSessionSharedStatus.PUBLIC)
    old_id = fork.store.seed(b"png", chat_image_gen_metadata(fork.source.id))

    fork.copy([_image_message(fork, old_id)])

    new_id = fork.file_map[old_id]
    assert fork.can_read(fork.reader, old_id)
    assert not fork.can_read(fork.reader, new_id)
    assert fork.can_read(fork.owner, new_id)


def test_branch_does_not_copy_a_file_its_owner_cannot_read() -> None:
    """A tool response is free text. An id in it must not turn another user's
    generated file, or a file of another kind, into a copy the owner can read."""
    fork = _Fork()
    foreign_session = fork.db.add_session(fork.reader.id)
    foreign_id = fork.store.seed(b"secret", chat_image_gen_metadata(foreign_session.id))
    upload_id = fork.store.seed(b"upload", None, file_origin=FileOrigin.CHAT_UPLOAD)
    missing_id = str(uuid4())
    responses = [
        _python_response(file_id) for file_id in (foreign_id, upload_id, missing_id)
    ]
    src = fork.source_message(
        message="Done.",
        tool_calls=[fork.tool_call(response=response) for response in responses],
    )

    fork.copy([src])

    assert fork.file_map == {}
    assert set(fork.store.records) == {foreign_id, upload_id}
    assert [tc.tool_call_response for tc in fork.branch_tool_calls()] == responses


def test_owner_can_branch_a_file_stamped_with_another_chat_they_own() -> None:
    """A branch made before copies existed points at its source's image."""
    fork = _Fork()
    other_session = fork.db.add_session(fork.owner.id)
    old_id = fork.store.seed(b"png", chat_image_gen_metadata(other_session.id))

    fork.copy([_image_message(fork, old_id)])

    assert fork.store.records[fork.file_map[old_id]].file_metadata == (
        chat_image_gen_metadata(fork.branch.id)
    )


def _delete_session_files(
    fork: _Fork, session: ChatSession, messages: list[ChatMessage]
) -> None:
    db_session = MagicMock()
    db_session.execute.return_value.tuples.return_value.all.return_value = [
        (message.id, message.files) for message in messages
    ]
    db_session.scalars.return_value.all.return_value = []
    with (
        patch("onyx.db.chat.get_default_file_store", return_value=fork.store),
        patch("onyx.db.chat.delete_orphaned_search_docs"),
    ):
        delete_messages_and_files_from_chat_session(session.id, db_session)


def _cited_output_fork() -> tuple[_Fork, ChatMessage, str, str]:
    fork = _Fork()
    output_id = fork.store.seed(b"a,b", chat_image_gen_metadata(fork.source.id))
    image_id = fork.store.seed(b"png", chat_image_gen_metadata(fork.source.id))
    src = fork.source_message(
        message=f"[out.csv]({build_full_frontend_file_url(output_id)})",
        tool_calls=[
            fork.tool_call(response=_python_response(output_id)),
            fork.tool_call(response="[]", generated_images=[_image(image_id)]),
        ],
        files=[{"id": output_id, "type": ChatFileType.TABULAR, "name": "out.csv"}],
    )
    fork.copy([src])
    return fork, src, output_id, image_id


def test_deleting_the_branch_keeps_the_source_files() -> None:
    fork, _, output_id, image_id = _cited_output_fork()

    _delete_session_files(fork, fork.branch, fork.branch_messages())

    assert {output_id, image_id} <= set(fork.store.records)
    assert fork.file_map[output_id] not in fork.store.records


def test_deleting_the_source_keeps_the_branch_files() -> None:
    fork, src, output_id, image_id = _cited_output_fork()

    _delete_session_files(fork, fork.source, [src])

    assert output_id not in fork.store.records
    assert {fork.file_map[output_id], fork.file_map[image_id]} <= set(
        fork.store.records
    )
