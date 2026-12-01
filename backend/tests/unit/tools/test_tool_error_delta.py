"""A failed CRM or Calendar Search call shows its error as the tool's result
delta, and replay of the saved result shows the same payload. An unexpected
exception shows and stores a generic message only.

The tool returns (or raises) and the chat renderer builds the packets, live
and on replay, so both are checked through `Tool.run` and `ToolRenderer`.
"""

from collections.abc import Callable, Generator
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from onyx.db.models import StoredToolResult
from onyx.llm.models import ToolResult, ToolResultMessage
from onyx.server.query_and_chat.placement import Placement
from onyx.server.query_and_chat.session_loading import (
    _parse_crm_tool_payload,
    create_calendar_search_packets,
    create_crm_search_packets,
)
from onyx.server.query_and_chat.streaming_models import (
    CalendarSearchToolDelta,
    CrmCreateToolDelta,
    CrmGetToolDelta,
    CrmListToolDelta,
    CrmLogInteractionToolDelta,
    CrmSearchToolDelta,
    CrmUpdateToolDelta,
    SectionEnd,
)
from onyx.tools.interface import Tool
from onyx.tools.models import (
    ToolCallException,
    ToolExecutionException,
)
from onyx.tools.tool_implementations.calendar.search_calendar_tool import (
    SearchCalendarTool,
)
from onyx.tools.tool_implementations.crm.crm_create_tool import CrmCreateTool
from onyx.tools.tool_implementations.crm.crm_get_tool import CrmGetTool
from onyx.tools.tool_implementations.crm.crm_list_tool import CrmListTool
from onyx.tools.tool_implementations.crm.crm_log_interaction_tool import (
    CrmLogInteractionTool,
)
from onyx.tools.tool_implementations.crm.crm_search_tool import CrmSearchTool
from onyx.tools.tool_implementations.crm.crm_update_tool import CrmUpdateTool
from onyx.tools.tool_implementations.error_delta import (
    PAYLOAD_TOOL_PACKETS,
    TOOL_ERROR_PREFIX,
    UNEXPECTED_TOOL_ERROR_MESSAGE,
    PayloadToolDelta,
    mask_unexpected_tool_error,
)
from onyx.tools.tool_implementations.payload_utils import payload_tool_result
from tests.unit.tools.payload_tool_harness import (
    DEFAULT_CALL_ID,
    render_tool_call,
    run_tool,
    run_tool_as_runner,
)

PLACEMENT = Placement(turn_index=2, tab_index=1)

ToolFactory = Callable[[Session], Tool]

TOOLS: list[tuple[ToolFactory, type[PayloadToolDelta]]] = [
    (lambda db: CrmSearchTool(1, db), CrmSearchToolDelta),
    (lambda db: CrmCreateTool(2, db, str(uuid4())), CrmCreateToolDelta),
    (lambda db: CrmUpdateTool(3, db), CrmUpdateToolDelta),
    (
        lambda db: CrmLogInteractionTool(4, db, str(uuid4())),
        CrmLogInteractionToolDelta,
    ),
    (lambda db: CrmListTool(5, db), CrmListToolDelta),
    (lambda db: CrmGetTool(6, db), CrmGetToolDelta),
    (lambda db: SearchCalendarTool(7, db), CalendarSearchToolDelta),
]
TOOL_IDS = [delta.__name__ for _, delta in TOOLS]


@pytest.fixture
def db_session() -> Generator[Session, None, None]:
    session = sessionmaker(bind=create_engine("sqlite://"))()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture(autouse=True)
def _stage_options(monkeypatch: pytest.MonkeyPatch) -> None:
    """The create, update and list tools read CRM settings on init."""
    for module in ("crm_create_tool", "crm_update_tool", "crm_list_tool"):
        path = f"onyx.tools.tool_implementations.crm.{module}"
        monkeypatch.setattr(
            f"{path}.get_allowed_contact_stages", lambda _db: ["lead", "active"]
        )
        monkeypatch.setattr(f"{path}.get_contact_category_options", lambda _db: [])


def _payload(packet_obj: Any) -> dict[str, Any]:
    assert isinstance(packet_obj, PayloadToolDelta)
    return packet_obj.payload


def test_wrapper_reraises_a_tool_call_error_and_it_shows_as_one_error_delta(
    db_session: Session,
) -> None:
    error = ToolCallException(message="trace detail", llm_facing_message="Bad id.")

    with pytest.raises(ToolCallException) as exc_info:
        with mask_unexpected_tool_error("crm_get"):
            raise error

    assert exc_info.value is error

    # The runner turns the error into the call's result; the renderer shows it
    # as the tool's own delta, once.
    tool = CrmGetTool(1, db_session)
    with patch.object(CrmGetTool, "_execute", side_effect=error):
        result = run_tool_as_runner(tool, entity_type="contact")
    assert result.is_error
    assert result.text == "Bad id."
    _start, packet, end = render_tool_call(tool, result, placement=PLACEMENT)
    assert packet.placement == PLACEMENT
    assert isinstance(packet.obj, CrmGetToolDelta)
    assert packet.obj.payload == {"error": "Bad id."}
    assert isinstance(end.obj, SectionEnd)


def test_wrapper_adds_no_error_on_success(db_session: Session) -> None:
    with mask_unexpected_tool_error("crm_get"):
        pass

    tool = CrmGetTool(1, db_session)
    result = payload_tool_result({"status": "ok"})
    with patch.object(CrmGetTool, "_execute", return_value=result):
        returned = run_tool_as_runner(tool, entity_type="contact")
    assert not returned.is_error
    _start, packet, _end = render_tool_call(tool, returned, placement=PLACEMENT)
    assert isinstance(packet.obj, CrmGetToolDelta)
    assert packet.obj.payload == {"status": "ok"}


def test_wrapper_hides_an_unexpected_error_behind_a_generic_one(
    db_session: Session,
) -> None:
    original = RuntimeError("password=hunter2 in a driver error")

    with pytest.raises(ToolCallException) as exc_info:
        with mask_unexpected_tool_error("crm_get"):
            raise original

    assert exc_info.value.__cause__ is original
    assert exc_info.value.llm_facing_message == UNEXPECTED_TOOL_ERROR_MESSAGE

    # Neither the result that the model reads (and the chat stores) nor the
    # delta that the UI shows carries the raw exception text.
    tool = CrmGetTool(1, db_session)
    with patch.object(CrmGetTool, "_execute", side_effect=original):
        result = run_tool_as_runner(tool, entity_type="contact")
    assert result.is_error
    assert result.text == UNEXPECTED_TOOL_ERROR_MESSAGE
    assert not result.text.startswith(TOOL_ERROR_PREFIX)
    _start, packet, _end = render_tool_call(tool, result, placement=PLACEMENT)
    assert isinstance(packet.obj, CrmGetToolDelta)
    assert packet.obj.payload == {"error": UNEXPECTED_TOOL_ERROR_MESSAGE}


class _Interrupt(BaseException):
    pass


@pytest.mark.parametrize(
    "error",
    [
        # The runner handles it itself and can emit a PacketException.
        ToolExecutionException("sandbox failed", emit_error_packet=True),
        _Interrupt(),
    ],
    ids=["ToolExecutionException", "BaseException"],
)
def test_wrapper_lets_runner_handled_errors_through(
    db_session: Session, error: BaseException
) -> None:
    with pytest.raises(type(error)) as exc_info:
        with mask_unexpected_tool_error("crm_get"):
            raise error

    assert exc_info.value is error

    # The tool body does not replace it either: it reaches the runner as is.
    tool = CrmGetTool(1, db_session)
    with patch.object(CrmGetTool, "_execute", side_effect=error):
        with pytest.raises(type(error)) as tool_exc_info:
            run_tool(tool, entity_type="contact")
    assert tool_exc_info.value is error


def test_cancellation_is_not_turned_into_a_tool_result(db_session: Session) -> None:
    """A BaseException (how the runtime cancels) passes through the runner too."""
    tool = CrmGetTool(1, db_session)
    with patch.object(CrmGetTool, "_execute", side_effect=_Interrupt()):
        with pytest.raises(_Interrupt):
            run_tool_as_runner(tool, entity_type="contact")


@pytest.mark.parametrize(("make_tool", "delta_type"), TOOLS, ids=TOOL_IDS)
def test_argument_error_shows_as_the_tool_delta(
    db_session: Session,
    make_tool: ToolFactory,
    delta_type: type[PayloadToolDelta],
) -> None:
    """Argument checks run before the main body; their errors show too."""
    tool = make_tool(db_session)

    with pytest.raises(ToolCallException) as exc_info:
        run_tool(tool, bogus_argument=1)

    result = run_tool_as_runner(tool, bogus_argument=1)
    assert result.is_error
    assert result.text == exc_info.value.llm_facing_message

    packets = render_tool_call(tool, result, {"bogus_argument": 1}, PLACEMENT)
    _start, packet, end = packets
    assert all(rendered.placement == PLACEMENT for rendered in packets)
    assert isinstance(packet.obj, delta_type)
    assert packet.obj.payload == {"error": exc_info.value.llm_facing_message}
    assert isinstance(end.obj, SectionEnd)


@pytest.mark.parametrize(
    "unexpected", [False, True], ids=["tool_call_error", "unexpected_error"]
)
def test_live_error_matches_replay(db_session: Session, unexpected: bool) -> None:
    """The chat saves the error result; replay renders the saved result with
    the renderer that showed it live."""
    tool = CrmGetTool(1, db_session)
    arguments = {
        "entity_type": "contact",
        "entity_id": str(uuid4()) if unexpected else "not-a-uuid",
    }

    with patch.object(
        CrmGetTool, "_get_contact", side_effect=RuntimeError("raw driver detail")
    ):
        result = run_tool_as_runner(tool, **arguments)

    _start, delta, section_end = render_tool_call(tool, result, arguments, PLACEMENT)
    assert isinstance(delta.obj, CrmGetToolDelta)
    assert isinstance(section_end.obj, SectionEnd)
    assert result.is_error
    assert "raw driver detail" not in result.text
    if unexpected:
        assert delta.obj.payload == {"error": UNEXPECTED_TOOL_ERROR_MESSAGE}

    # What the chat stores for the call, after a database round trip.
    saved = StoredToolResult.model_validate(
        ToolResultMessage(
            tool_call_id=DEFAULT_CALL_ID,
            tool_name=tool.name,
            content=result.content,
            is_error=result.is_error,
        ).model_dump(mode="json")
    )
    _start, replayed, replayed_end = render_tool_call(tool, saved, arguments, PLACEMENT)
    assert isinstance(replayed.obj, CrmGetToolDelta)
    assert isinstance(replayed_end.obj, SectionEnd)
    assert replayed.obj.payload == delta.obj.payload
    assert set(replayed.obj.payload) == {"error"}


@pytest.mark.parametrize(("make_tool", "delta_type"), TOOLS, ids=TOOL_IDS)
def test_renderer_shows_each_payload_tool_with_its_own_packets(
    db_session: Session,
    make_tool: ToolFactory,
    delta_type: type[PayloadToolDelta],
) -> None:
    """A finished call is exactly start, result delta, section end, with the
    tool's own packet classes, for a result and for an error."""
    tool = make_tool(db_session)
    start_type, registered_delta_type = PAYLOAD_TOOL_PACKETS[tool.name]
    assert registered_delta_type is delta_type

    success = payload_tool_result({"status": "ok", "results": [{"id": "1"}]})
    failure = ToolResult(content="Bad id.", is_error=True)
    for result, expected_payload in (
        (success, {"status": "ok", "results": [{"id": "1"}]}),
        (failure, {"error": "Bad id."}),
    ):
        packets = render_tool_call(tool, result, placement=PLACEMENT)
        assert [type(packet.obj) for packet in packets] == [
            start_type,
            delta_type,
            SectionEnd,
        ]
        assert all(packet.placement == PLACEMENT for packet in packets)
        assert _payload(packets[1].obj) == expected_payload


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        (
            "Tool failed with error: 'query' is required.",
            {"error": "'query' is required."},
        ),
        ('{"status": "ok"}', {"status": "ok"}),
        ("[1, 2]", {"result": [1, 2]}),
        ("not json", {"result": "not json"}),
        (None, {}),
    ],
)
def test_parse_crm_tool_payload(stored: str | None, expected: dict[str, Any]) -> None:
    assert _parse_crm_tool_payload(stored) == expected


def test_replay_packets_carry_the_error() -> None:
    stored = "Tool failed with error: Could not find a contact with that ID."
    for packets in (
        create_crm_search_packets(stored, turn_index=0),
        create_calendar_search_packets(stored, turn_index=0),
    ):
        _start, delta, _end = packets
        assert isinstance(delta.obj, CrmSearchToolDelta | CalendarSearchToolDelta)
        assert delta.obj.payload == {"error": "Could not find a contact with that ID."}
