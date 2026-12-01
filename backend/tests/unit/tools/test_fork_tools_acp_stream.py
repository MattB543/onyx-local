"""The fork's tools on chat's v2 wire (upstream #17986, `acp_stream.py`).

A client that sends `protocol_version=2` gets the chat stream as ACP updates.
The translator opens a `tool_call` only for the start packets it knows, so the
CRM tools and Calendar Search each need an entry: without one their packets
arrive as notices outside any call, and no client can show the call.

No client of the fork asks for v2 yet (the web app reads the v1 packets). The
entries keep the tools working for the first one that does.
"""

from typing import Any

import pytest

from onyx.chat.renderer import ToolRenderer
from onyx.llm.models import ToolCall, ToolResult
from onyx.server.query_and_chat.acp_stream import _TOOL_STARTS, ChatAcpTranslator
from onyx.server.query_and_chat.placement import Placement
from onyx.server.query_and_chat.streaming_models import Packet, ToolCallDebug
from onyx.tools.tool_implementations.error_delta import PAYLOAD_TOOL_PACKETS
from onyx.tools.tool_implementations.payload_utils import payload_tool_result

PLACEMENT = Placement(turn_index=2, tab_index=1)
TOOL_NAMES = sorted(PAYLOAD_TOOL_PACKETS)


def _packets(tool_name: str, result: ToolResult) -> list[Packet]:
    """Every packet of one finished call, as the chat runtime renders it: the
    result arrives as an update, then as the completion."""
    renderer = ToolRenderer(
        ToolCall(id="call-1", name=tool_name, arguments={}), PLACEMENT, 7
    )
    packets = renderer.start()
    packets += renderer.update(result.details, "" if result.is_error else result.text)
    packets += renderer.complete(result)
    return [packet for packet in packets if not isinstance(packet.obj, ToolCallDebug)]


def _updates(tool_name: str, result: ToolResult) -> list[dict[str, Any]]:
    translator = ChatAcpTranslator()
    return [
        update
        for packet in _packets(tool_name, result)
        # The route dumps each streamed object before it translates it.
        for update in translator.translate(packet.model_dump())
    ]


def _packet_type(update: dict[str, Any]) -> str:
    return update["_meta"]["onyx"]["packet"]["type"]


def test_every_fork_tool_has_a_start_entry() -> None:
    start_types = {
        start.model_fields["type"].default
        for start, _delta in PAYLOAD_TOOL_PACKETS.values()
    }
    assert len(start_types) == 7
    assert start_types <= set(_TOOL_STARTS)


@pytest.mark.parametrize("tool_name", TOOL_NAMES)
def test_a_fork_tool_call_is_one_tool_call_that_completes(tool_name: str) -> None:
    start_type, delta_type = PAYLOAD_TOOL_PACKETS[tool_name]
    payload = {"status": "ok", "results": [{"id": "1", "name": "Ada"}]}

    opened, result, closed = _updates(tool_name, payload_tool_result(payload))

    kind, title = _TOOL_STARTS[start_type.model_fields["type"].default]
    assert opened["sessionUpdate"] == "tool_call"
    assert (opened["kind"], opened["title"], opened["status"]) == (
        kind,
        title,
        "in_progress",
    )
    assert _packet_type(opened) == start_type.model_fields["type"].default
    # The id that the web's chat adapter gives the same call.
    assert opened["toolCallId"] == "tc:2-1"

    # The tool's own delta rides on the call, payload whole; no generic
    # `custom_tool_delta` and no notice outside the call.
    assert result["sessionUpdate"] == "tool_call_update"
    assert result["toolCallId"] == opened["toolCallId"]
    assert _packet_type(result) == delta_type.model_fields["type"].default
    assert result["_meta"]["onyx"]["packet"]["payload"] == payload
    assert "status" not in result

    assert closed["sessionUpdate"] == "tool_call_update"
    assert _packet_type(closed) == "section_end"
    assert closed["status"] == "completed"


@pytest.mark.parametrize("tool_name", TOOL_NAMES)
def test_a_failed_fork_tool_call_closes_as_failed(tool_name: str) -> None:
    """A failed call has no `error` packet: its delta carries the message, and
    that is what marks the call failed."""
    failure = ToolResult(content="No contact has that id.", is_error=True)

    opened, result, closed = _updates(tool_name, failure)

    assert opened["sessionUpdate"] == "tool_call"
    assert result["_meta"]["onyx"]["packet"]["payload"] == {
        "error": "No contact has that id."
    }
    assert closed["status"] == "failed"
    assert all("method" not in update for update in (opened, result, closed))
