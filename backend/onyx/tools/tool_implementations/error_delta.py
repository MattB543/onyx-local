"""Fork: how the CRM and Calendar Search tools ("payload tools") show in chat.

A payload tool returns one JSON object as its result text. The chat renderer
(`onyx.chat.renderer.ToolRenderer`) turns that text into the tool's own start
and delta packets, live and when a saved chat is reloaded, so both always show
the same payload. Session replay of chats saved before the shared runtime
(`session_loading.py`) uses the same parser on the stored response text.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from onyx.server.query_and_chat.streaming_models import (
    CalendarSearchToolDelta,
    CalendarSearchToolStart,
    CrmCreateToolDelta,
    CrmCreateToolStart,
    CrmGetToolDelta,
    CrmGetToolStart,
    CrmListToolDelta,
    CrmListToolStart,
    CrmLogInteractionToolDelta,
    CrmLogInteractionToolStart,
    CrmSearchToolDelta,
    CrmSearchToolStart,
    CrmUpdateToolDelta,
    CrmUpdateToolStart,
)
from onyx.tools.constants import (
    CALENDAR_SEARCH_TOOL_NAME,
    CRM_CREATE_TOOL_NAME,
    CRM_GET_TOOL_NAME,
    CRM_LIST_TOOL_NAME,
    CRM_LOG_INTERACTION_TOOL_NAME,
    CRM_SEARCH_TOOL_NAME,
    CRM_UPDATE_TOOL_NAME,
)
from onyx.tools.models import ToolCallException, ToolExecutionException
from onyx.utils.logger import setup_logger

logger = setup_logger()

ERROR_PAYLOAD_KEY = "error"
UNEXPECTED_TOOL_ERROR_MESSAGE = "The tool failed unexpectedly. Please try again."
# The tool runner stores an unexpected failure as this prefix plus the error
# (`onyx.tools.interface._invoke_tool`, and the runner it replaced).
TOOL_ERROR_PREFIX = "Tool failed with error: "

PayloadToolStart = (
    CalendarSearchToolStart
    | CrmCreateToolStart
    | CrmGetToolStart
    | CrmListToolStart
    | CrmLogInteractionToolStart
    | CrmSearchToolStart
    | CrmUpdateToolStart
)

PayloadToolDelta = (
    CalendarSearchToolDelta
    | CrmCreateToolDelta
    | CrmGetToolDelta
    | CrmListToolDelta
    | CrmLogInteractionToolDelta
    | CrmSearchToolDelta
    | CrmUpdateToolDelta
)

# Tool name -> the packets that show its call and its result.
PAYLOAD_TOOL_PACKETS: dict[
    str, tuple[type[PayloadToolStart], type[PayloadToolDelta]]
] = {
    CRM_SEARCH_TOOL_NAME: (CrmSearchToolStart, CrmSearchToolDelta),
    CRM_CREATE_TOOL_NAME: (CrmCreateToolStart, CrmCreateToolDelta),
    CRM_UPDATE_TOOL_NAME: (CrmUpdateToolStart, CrmUpdateToolDelta),
    CRM_LOG_INTERACTION_TOOL_NAME: (
        CrmLogInteractionToolStart,
        CrmLogInteractionToolDelta,
    ),
    CRM_LIST_TOOL_NAME: (CrmListToolStart, CrmListToolDelta),
    CRM_GET_TOOL_NAME: (CrmGetToolStart, CrmGetToolDelta),
    CALENDAR_SEARCH_TOOL_NAME: (CalendarSearchToolStart, CalendarSearchToolDelta),
}


def payload_from_tool_response(
    response_text: str | None, is_error: bool = False
) -> dict[str, Any]:
    """The payload that a payload tool's result delta carries, read from the
    tool's result text. A failed call becomes ``{"error": message}``."""
    if not response_text:
        return {}
    if is_error or response_text.startswith(TOOL_ERROR_PREFIX):
        return {ERROR_PAYLOAD_KEY: response_text.removeprefix(TOOL_ERROR_PREFIX)}
    try:
        payload = json.loads(response_text)
    except json.JSONDecodeError:
        return {"result": response_text}
    if isinstance(payload, dict):
        return payload
    return {"result": payload}


@contextmanager
def mask_unexpected_tool_error(tool_name: str) -> Iterator[None]:
    """Turn an unexpected exception into a ToolCallException with a generic
    message, so the model, the UI and the stored result never show the raw
    exception text. The runner returns a ToolCallException to the model as the
    call's error result, which the renderer shows as the tool's result delta.

    ToolExecutionException passes through: the runner handles it itself.
    Cancellation is a BaseException and is not caught here."""
    try:
        yield
    except (ToolCallException, ToolExecutionException):
        raise
    except Exception as e:
        logger.exception("Unexpected error in the %s tool", tool_name)
        raise ToolCallException(
            message=f"Unexpected {type(e).__name__}: {e}",
            llm_facing_message=UNEXPECTED_TOOL_ERROR_MESSAGE,
        ) from e
