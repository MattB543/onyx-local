"""Fork: token counts of raw chat uploads when a chat's attachments are loaded.

A raw chat upload has no UserFile row. Its stored count is read from the file
record on the request thread (loader workers get no Session); without one, a
raw text upload is counted from its extracted text in the worker, with a
counter that was built on the request thread.

These tests lived in `test_chat_utils.py` until upstream removed that file
with the loader's move onto the shared runtime (#16880).
"""

from collections.abc import Callable
from io import BytesIO
from threading import get_ident
from unittest.mock import MagicMock, patch

from onyx.chat.files import (
    _load_chat_file,
    add_raw_upload_token_counts,
    load_chat_files,
)
from onyx.file_store.models import ChatFileInput, ChatFileType, FileDescriptor


def _raw_input(file_type: ChatFileType, name: str) -> ChatFileInput:
    """What `prepare_chat_file_inputs` gives a raw upload: no count."""
    descriptor: FileDescriptor = {"id": "raw-file-1", "type": file_type, "name": name}
    return ChatFileInput(descriptor=descriptor, token_count=0, content_pending=False)


def test_raw_chat_upload_takes_its_stored_token_count() -> None:
    db_session = MagicMock()
    file_store = MagicMock()
    file_store.read_file.return_value = BytesIO(b"image-bytes")
    inputs = [_raw_input(ChatFileType.IMAGE, "image.png")]

    with (
        patch("onyx.chat.files.get_default_file_store", return_value=file_store),
        patch(
            "onyx.chat.files.get_chat_upload_token_count", return_value=17
        ) as mock_get_chat_upload_token_count,
        patch("onyx.chat.files.build_text_token_estimator") as mock_build_estimator,
    ):
        estimate_tokens = add_raw_upload_token_counts(inputs, db_session)
        loaded_file = load_chat_files(inputs, estimate_tokens=estimate_tokens)[0]

        assert loaded_file.file_id == "raw-file-1"
        # `.content` is loaded lazily from the (patched) file store.
        assert loaded_file.content == b"image-bytes"

    assert loaded_file.token_count == 17
    mock_get_chat_upload_token_count.assert_called_once_with(
        file_id="raw-file-1",
        db_session=db_session,
    )
    # A stored count needs no estimate, so the default model is never read.
    assert estimate_tokens is None
    mock_build_estimator.assert_not_called()


def test_user_file_keeps_its_own_count_and_is_not_looked_up() -> None:
    descriptor: FileDescriptor = {
        "id": "file-1",
        "type": ChatFileType.PLAIN_TEXT,
        "name": "note.txt",
        "user_file_id": "11111111-1111-1111-1111-111111111111",
    }
    inputs = [
        ChatFileInput(descriptor=descriptor, token_count=5, content_pending=False)
    ]

    with (
        patch("onyx.chat.files.get_chat_upload_token_count") as mock_stored_count,
        patch("onyx.chat.files.build_text_token_estimator") as mock_build_estimator,
    ):
        estimate_tokens = add_raw_upload_token_counts(inputs, MagicMock())

    assert estimate_tokens is None
    assert inputs[0].token_count == 5
    mock_stored_count.assert_not_called()
    mock_build_estimator.assert_not_called()


def test_raw_text_upload_without_stored_count_is_estimated_from_its_text() -> None:
    """The estimator is built from the Session on the caller's thread; the
    worker only calls it."""
    caller_thread = get_ident()
    db_session = MagicMock()
    file_store = MagicMock()

    def _read_file_side_effect(file_id: str, mode: str = "b") -> BytesIO:  # noqa: ARG001
        if file_id == "raw-file-1":
            return BytesIO(b"hello world")
        raise FileNotFoundError(file_id)

    file_store.read_file.side_effect = _read_file_side_effect

    def _extract_file_text_side_effect(
        file: BytesIO, file_name: str, break_on_unprocessable: bool
    ) -> str:
        del file_name, break_on_unprocessable  # accepted to match signature
        return file.read().decode("utf-8")

    def _build_estimator(session: MagicMock) -> Callable[[str], int]:
        assert get_ident() == caller_thread
        assert session is db_session
        return lambda text: len(text.split()) + 1

    inputs = [_raw_input(ChatFileType.PLAIN_TEXT, "note.txt")]
    with (
        patch("onyx.chat.files.get_default_file_store", return_value=file_store),
        patch("onyx.chat.files.get_chat_upload_token_count", return_value=None),
        patch(
            "onyx.chat.files.extract_file_text",
            side_effect=_extract_file_text_side_effect,
        ),
        # Upstream moved the plaintext cache helper to the file store module.
        patch("onyx.file_store.utils.get_default_file_store", return_value=file_store),
        patch("onyx.file_store.utils.store_plaintext"),
        patch(
            "onyx.chat.files.build_text_token_estimator",
            side_effect=_build_estimator,
        ) as mock_build_estimator,
    ):
        estimate_tokens = add_raw_upload_token_counts(inputs, db_session)
        loaded_file = load_chat_files(inputs, estimate_tokens=estimate_tokens)[0]

        assert loaded_file.content == b"hello world"

    assert loaded_file.content_text == "hello world"
    assert loaded_file.token_count == 3
    mock_build_estimator.assert_called_once()


def test_load_continues_when_the_estimator_cannot_be_built() -> None:
    inputs = [_raw_input(ChatFileType.PLAIN_TEXT, "note.txt")]
    with (
        patch("onyx.chat.files.get_chat_upload_token_count", return_value=None),
        patch(
            "onyx.chat.files.build_text_token_estimator",
            side_effect=RuntimeError("no default model"),
        ),
    ):
        assert add_raw_upload_token_counts(inputs, MagicMock()) is None
    assert inputs[0].token_count == 0


def test_load_chat_file_keeps_count_when_estimator_fails() -> None:
    def _broken_estimator(_text: str) -> int:
        raise RuntimeError("tokenizer unavailable")

    with patch("onyx.chat.files.get_or_extract_plaintext", return_value="hello world"):
        loaded_file = _load_chat_file(
            {"id": "raw-file-1", "type": ChatFileType.PLAIN_TEXT, "name": "note.txt"},
            0,
            False,
            estimate_tokens=_broken_estimator,
        )

    assert loaded_file.content_text == "hello world"
    assert loaded_file.token_count == 0
