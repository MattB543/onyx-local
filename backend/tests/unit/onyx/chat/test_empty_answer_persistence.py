"""Fork guarantee: a finished response always replaces the reserved row's
placeholder ("Response was terminated prior to completion, try regenerating.").

Before the shared runtime, a run that completed with no answer text raised
before the save, and the placeholder stayed in the chat for good, with no tool
calls. It then misled every later turn (fork commit 393aa6252b). The shared
runtime saves through `save_chat_response_to_db`; these tests pin that a run
whose answer text is empty, and a run that failed, are both saved with the
content that was captured (tool calls included), and never left to the
placeholder.
"""

from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

from onyx.agents.models import (
    ExecutionStatus,
    RunState,
    RunStatus,
    StepRecord,
    ToolExecutionRecord,
)
from onyx.chat.models import ChatResponseSnapshot
from onyx.chat.presentation import project_response
from onyx.db.chat_response import save_chat_response_to_db
from onyx.db.models import ChatMessage
from onyx.llm.models import AssistantMessage, TextContent, ToolCall, ToolResultMessage

_RESPONSE_ID = 41
_LOOKUP_TOOL_ID = 5


def _completed_run_with_empty_answer() -> RunState:
    """A search-heavy turn whose final generation carries no text."""
    call = ToolCall(id="call_1", name="lookup", arguments={"q": "team lead"})
    return RunState(
        run_id=str(_RESPONSE_ID),
        agent_id=str(uuid4()),
        status=RunStatus.COMPLETE,
        steps=[
            StepRecord(
                message=AssistantMessage(id=f"{_RESPONSE_ID}:0", content=[call]),
                generation_status=ExecutionStatus.COMPLETE,
                tools={
                    "call_1": ToolExecutionRecord(
                        status=ExecutionStatus.COMPLETE,
                        result=ToolResultMessage(
                            id=f"{_RESPONSE_ID}:0:result:call_1",
                            content='{"lead": "Ada"}',
                            tool_call_id="call_1",
                            tool_name="lookup",
                        ),
                    )
                },
            ),
            StepRecord(
                message=AssistantMessage(
                    id=f"{_RESPONSE_ID}:1", content=[TextContent(text="")]
                ),
                generation_status=ExecutionStatus.COMPLETE,
            ),
        ],
        answer_step_index=1,
    )


def _save(response: ChatResponseSnapshot) -> tuple[str, MagicMock, Any]:
    """Run upstream's save with the database stubbed. Returns the answer it
    chose, the stubbed `save_chat_turn` and the reserved message row."""
    chat_session_id = uuid4()
    message = MagicMock(spec=ChatMessage)
    message.chat_session_id = chat_session_id
    message.chat_session.incognito_record_mode = None
    message.error = None

    with (
        patch("onyx.db.chat_response.get_session_with_current_tenant") as open_session,
        patch("onyx.db.chat_response.save_chat_turn") as save_chat_turn,
    ):
        session = open_session.return_value.__enter__.return_value
        session.get.side_effect = lambda model, _key: (
            message if model is ChatMessage else None
        )
        answer = save_chat_response_to_db(
            message_id=_RESPONSE_ID,
            chat_session_id=chat_session_id,
            expected_persist_content=True,
            response=response,
        )
    return answer, save_chat_turn, message


def test_completed_run_with_empty_answer_is_saved_with_its_tool_calls() -> None:
    response = project_response(
        _completed_run_with_empty_answer(), tool_ids={"lookup": _LOOKUP_TOOL_ID}
    )

    # The projection keeps the turn: an empty answer, not a missing one.
    assert response.answer == ""
    assert response.error is None and not response.cancelled
    assert [call.tool_name for call in response.tool_calls] == ["lookup"]
    assert response.tool_calls[0].tool_call_response == '{"lead": "Ada"}'
    assert response.response is not None

    answer, save_chat_turn, message = _save(response)

    # The save runs (it used to raise here), so the row's placeholder text is
    # overwritten with the real, empty answer and the tool calls are stored.
    assert answer == ""
    save_chat_turn.assert_called_once()
    saved = save_chat_turn.call_args.kwargs
    assert saved["message_text"] == ""
    assert saved["assistant_message"] is message
    assert [call.tool_name for call in saved["tool_calls"]] == ["lookup"]
    assert saved["response_record"] is response.response
    assert message.error is None


def test_failed_run_is_saved_with_its_error_not_left_as_the_placeholder() -> None:
    # What the runtime saves when a response fails before it has any output.
    response = ChatResponseSnapshot(
        answer=None,
        reasoning=None,
        request_params=None,
        citation_to_doc={},
        tool_calls=[],
        is_clarification=False,
        all_search_docs={},
        pre_answer_processing_time=None,
        response=None,
        cancelled=False,
        error="The model provider could not complete this request.",
    )

    answer, save_chat_turn, message = _save(response)

    assert answer == ""
    save_chat_turn.assert_called_once()
    assert save_chat_turn.call_args.kwargs["message_text"] == ""
    assert message.error == "The model provider could not complete this request."
