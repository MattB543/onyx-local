"""Run and render the fork's payload tools (CRM, Calendar Search) in tests the
way the chat runtime does.

A payload tool returns its payload as the result text. The chat renderer turns
that text into the tool's start and delta packets, live and on replay.
"""

from typing import Any

from onyx.agents.tools import ToolInvocation
from onyx.chat.renderer import ToolRenderer
from onyx.llm.cancellation import CancellationSignal
from onyx.llm.models import ToolCall, ToolResult, ToolResultFields
from onyx.server.query_and_chat.placement import Placement
from onyx.server.query_and_chat.streaming_models import Packet, ToolCallDebug
from onyx.tools.interface import Tool
from onyx.tools.models import ToolContext

DEFAULT_CALL_ID = "call-1"
DEFAULT_PLACEMENT = Placement(turn_index=0, tab_index=0)


def tool_invocation(
    arguments: dict[str, Any], call_id: str = DEFAULT_CALL_ID
) -> ToolInvocation:
    return ToolInvocation(
        call_id=call_id,
        arguments=arguments,
        cancellation=CancellationSignal(),
        update=lambda _progress: None,
    )


def run_tool(tool: Tool, **arguments: Any) -> ToolResult:
    """Run the tool body with the model's arguments.

    A rejected call raises ToolCallException here, as the tool raises it. The
    runner (`run_tool_as_runner`) is what turns it into an error result.
    """
    result = tool._run(tool_invocation(arguments), ToolContext())
    assert isinstance(result, ToolResult)
    return result


def run_tool_as_runner(tool: Tool, **arguments: Any) -> ToolResult:
    """Run the tool through its public entry point, as the chat runtime does:
    a rejected or failed call comes back as an error result."""
    result = tool.run(tool_invocation(arguments), ToolContext())
    assert isinstance(result, ToolResult)
    return result


def _renderer(
    tool: Tool,
    arguments: dict[str, Any] | None,
    placement: Placement,
) -> ToolRenderer:
    return ToolRenderer(
        ToolCall(id=DEFAULT_CALL_ID, name=tool.name, arguments=arguments or {}),
        placement,
        tool.id,
    )


def _without_debug(packets: list[Packet]) -> list[Packet]:
    # Integration-test mode adds a debug packet in front of the start packet.
    return [packet for packet in packets if not isinstance(packet.obj, ToolCallDebug)]


def start_packet(
    tool: Tool,
    placement: Placement = DEFAULT_PLACEMENT,
    arguments: dict[str, Any] | None = None,
) -> Packet:
    """The packet that shows the call when the tool starts."""
    (packet,) = _without_debug(_renderer(tool, arguments, placement).start())
    return packet


def render_tool_call(
    tool: Tool,
    # A tool's result, or the record of one that the chat saved (upstream
    # split the two classes in #18155; the renderer takes what they share).
    result: ToolResultFields | None,
    arguments: dict[str, Any] | None = None,
    placement: Placement = DEFAULT_PLACEMENT,
) -> list[Packet]:
    """Every packet of one finished call: start, result delta, section end.

    The runtime publishes a result twice: as an update that carries its text
    (empty for an error), then as the completion. Both run here, so a payload
    tool that also showed its result as a generic delta would fail the tests.
    """
    renderer = _renderer(tool, arguments, placement)
    output = renderer.start()
    if result is not None:
        output += renderer.update(
            result.details, "" if result.is_error else result.text
        )
    output += renderer.complete(result)
    return _without_debug(output)


def result_packet(
    tool: Tool,
    result: ToolResultFields,
    placement: Placement = DEFAULT_PLACEMENT,
) -> Packet:
    """The delta packet that shows the call's result."""
    _start, delta, _end = render_tool_call(tool, result, placement=placement)
    return delta
