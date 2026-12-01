"""A large CRM or Calendar Search result keeps its card.

The fork's seven tools return one JSON object as their result text, and the
chat renderer builds each call's card from that text, live and from the saved
result when the chat is reloaded (`onyx.chat.renderer`, PAYLOAD_TOOL_PACKETS).

Upstream #18155 replaces a large tool result before the run records and
streams it, in a chat that has a sandbox VM
(`onyx.tools.tool_implementations.sandbox.spill.spill_large_result`, the chat
agent's `prepare_tool_result` hook): over 50,000 characters, or once the
step's 200,000-character budget is used, the full text goes to a file in the
VM and the model, the card and the saved result get a note with a preview.
That text is not the tool's JSON object, so a fork card would show raw text.
The fork tools are therefore never spilled. A chat without a sandbox VM (the
fork's normal state) installs no hook at all.

The tools already compact their payload for the model (`payload_utils`: a
string keeps 1,200 characters, a list 25 items), but a full page of records
with long notes and summaries is still over the limit, and it is an ordinary
`crm_list` or `crm_get` result.
"""

import json
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from onyx.agents.models import ToolResultContext
from onyx.chat.renderer import SPILLED_OUTPUT_NOTE, ToolRenderer
from onyx.db.models import StoredToolResult
from onyx.llm.models import ToolCall, ToolResult, ToolResultFields, ToolResultMessage
from onyx.server.features.build.sandbox.models import HarnessSandboxRef
from onyx.server.query_and_chat.placement import Placement
from onyx.server.query_and_chat.streaming_models import (
    CustomToolDelta,
    Packet,
    SectionEnd,
    ToolCallDebug,
)
from onyx.tools.tool_implementations.error_delta import PAYLOAD_TOOL_PACKETS
from onyx.tools.tool_implementations.payload_utils import (
    compact_tool_payload_for_model,
    payload_tool_result,
)
from onyx.tools.tool_implementations.sandbox import spill
from onyx.tools.tool_implementations.sandbox.spill import (
    RESULT_MAX_CHARS,
    STEP_MAX_CHARS,
    spill_large_result,
)
from onyx.tools.tool_implementations.sandbox.turn import SandboxTurn

FORK_TOOL_NAMES = sorted(PAYLOAD_TOOL_PACKETS)
PLACEMENT = Placement(turn_index=0, tab_index=0)


def _page(records: int) -> dict[str, Any]:
    """A page of records with long notes and summaries, as `crm_list` returns
    one, after the compaction that every fork tool applies to its payload."""
    return compact_tool_payload_for_model(
        {
            "status": "ok",
            "entity_type": "contact",
            "results": [
                {
                    "id": str(uuid4()),
                    "full_name": f"Contact {index}",
                    "notes": f"Met at the {index} summit. " * 300,
                    "last_interaction_summary": f"Call {index} about funding. " * 300,
                }
                for index in range(records)
            ],
            "total_items": records,
            "page_num": 0,
            "page_size": 25,
        }
    )


def _large_payload() -> dict[str, Any]:
    return _page(25)


@pytest.fixture
def turn(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """The turn of a chat that has a sandbox VM. Its writes succeed."""
    fake = MagicMock(spec=SandboxTurn)
    fake.start_call.return_value = HarnessSandboxRef(
        tenant_id="t", sandbox_id=uuid4(), session_id=uuid4()
    )
    fake.sandbox = MagicMock()
    monkeypatch.setattr(spill, "_evict", lambda *_args: None)
    return fake


def _prepared(
    turn: MagicMock,
    name: str,
    result: ToolResult,
    step_results: tuple[ToolResultMessage, ...] = (),
) -> ToolResult:
    """What the chat agent's hook makes of a result before the run records
    and streams it."""
    return spill_large_result(
        turn,
        ToolResultContext(
            message_id="run:0",
            calls=(ToolCall(id="call-1", name=name, arguments={}),),
            result=result,
            step_results=step_results,
        ),
        shell_name="exec_command",
        code_mode_run_name=None,
    )


def _rendered(name: str, result: ToolResultFields) -> list[Packet]:
    """The packets of one finished call, as the runtime publishes them: the
    result as an update, then as the completion."""
    renderer = ToolRenderer(
        ToolCall(id="call-1", name=name, arguments={}), PLACEMENT, 7
    )
    output = renderer.start()
    output += renderer.update(result.details, "" if result.is_error else result.text)
    output += renderer.complete(result)
    return [packet for packet in output if not isinstance(packet.obj, ToolCallDebug)]


def _saved(name: str, result: ToolResult) -> StoredToolResult:
    """The call's result after the chat saved it and a reload read it."""
    return StoredToolResult.model_validate(
        ToolResultMessage(
            tool_call_id="call-1",
            tool_name=name,
            content=result.content,
            details=result.details,
            is_error=result.is_error,
        ).model_dump(mode="json")
    )


@pytest.mark.parametrize("name", FORK_TOOL_NAMES)
def test_large_fork_result_is_not_spilled_and_keeps_its_card(
    turn: MagicMock, name: str
) -> None:
    payload = _large_payload()
    result = payload_tool_result(payload)
    assert len(result.content) > RESULT_MAX_CHARS

    prepared = _prepared(turn, name, result)

    # The model, the stream and the saved result get the tool's own text.
    assert prepared == result
    assert json.loads(prepared.content) == payload
    turn.start_call.assert_not_called()
    turn.sandbox.write_file.assert_not_called()

    start_type, delta_type = PAYLOAD_TOOL_PACKETS[name]
    for shown in (prepared, _saved(name, prepared)):
        start, delta, end = _rendered(name, shown)
        assert isinstance(start.obj, start_type)
        assert isinstance(delta.obj, delta_type)
        assert isinstance(end.obj, SectionEnd)
        # The card gets every record, live and on a reload.
        assert delta.obj.payload == payload


@pytest.mark.parametrize("name", FORK_TOOL_NAMES)
def test_fork_result_is_not_spilled_when_the_step_budget_is_used(
    turn: MagicMock, name: str
) -> None:
    """Any other result spills once the other results of its step used the
    step's budget, even when it is under the limit of one result."""
    payload = _page(4)
    result = payload_tool_result(payload)
    assert 6_000 < len(result.content) < RESULT_MAX_CHARS
    earlier = ToolResultMessage(
        tool_call_id="call-0", tool_name="fetch", content="x" * STEP_MAX_CHARS
    )

    prepared = _prepared(turn, name, result, step_results=(earlier,))

    assert prepared == result
    turn.sandbox.write_file.assert_not_called()
    _start, delta, _end = _rendered(name, prepared)
    assert delta.obj.payload == payload  # ty: ignore[unresolved-attribute]


def test_the_same_text_from_another_tool_does_spill(turn: MagicMock) -> None:
    """The control: the limits are real, and what they leave is no longer the
    tool's JSON object."""
    result = payload_tool_result(_large_payload())

    prepared = _prepared(turn, "some_mcp_action", result)

    turn.sandbox.write_file.assert_called_once()
    assert prepared.content.startswith("<persisted-output ")
    with pytest.raises(json.JSONDecodeError):
        json.loads(prepared.content)
    # Its generic card shows the head and the tail with a note.
    shown = [
        packet.obj
        for packet in _rendered("some_mcp_action", prepared)
        if isinstance(packet.obj, CustomToolDelta)
    ]
    assert shown and all(SPILLED_OUTPUT_NOTE in str(obj.data) for obj in shown)
