"""Fork additions to the chat system prompt under the shared runtime: the
user's timezone (date line and the calendar-tool instruction) and the CRM
guidance. `ChatFeature` builds its prompt with `build_chat_prompt` on every
step, passing the timezone of the request, also after a restoration."""

from collections.abc import Generator
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from onyx.agents.models import (
    AgentState,
    ExecutionCheckpoint,
    RunProgress,
    RunState,
    RunStatus,
)
from onyx.chat.agent import ChatFeature
from onyx.chat.models import ChatPrompt
from onyx.chat.prompt_utils import build_chat_prompt
from onyx.chat.restoration import restore_chat_agent
from onyx.file_store.models import ExtractedContextFiles
from onyx.llm.model_response import Delta
from onyx.llm.models import UserMessage
from onyx.prompts.tool_prompts import CRM_GUIDANCE
from onyx.tools.interface import Tool
from onyx.tools.tool_implementations.calendar.search_calendar_tool import (
    SearchCalendarTool,
)
from onyx.tools.tool_implementations.crm.crm_search_tool import CrmSearchTool
from tests.unit.onyx.agents.fakes import ScriptedLLM, run_agent

TIMEZONE = "America/New_York"
CALENDAR_INSTRUCTION = f'the timezone parameter set to "{TIMEZONE}"'


@pytest.fixture
def db_session() -> Generator[Session, None, None]:
    session = sessionmaker(bind=create_engine("sqlite://"))()
    try:
        yield session
    finally:
        session.close()


def _prompt(tools: list[Tool], timezone: str | None) -> ChatPrompt:
    # The company context comes from the settings store (Redis).
    with patch("onyx.chat.prompt_utils.get_company_context", return_value=None):
        return build_chat_prompt(
            tools=tools,
            persona=None,
            custom_prompt=None,
            base_prompt="You are a helpful assistant.",
            files=ExtractedContextFiles(
                file_texts=[],
                image_files=[],
                use_as_search_filter=False,
                total_token_count=0,
                file_metadata=[],
                uncapped_token_count=None,
            ),
            memory=None,
            inject_memories=False,
            reminders_enabled=True,
            results=[],
            previous_results=[],
            is_last_step=False,
            timezone=timezone,
        )


def _system_text(prompt: ChatPrompt) -> str:
    assert prompt.system_prompt is not None
    return prompt.system_prompt.text


def test_timezone_reaches_the_date_line_and_the_calendar_instruction(
    db_session: Session,
) -> None:
    tools: list[Tool] = [SearchCalendarTool(tool_id=1, db_session=db_session)]

    text = _system_text(_prompt(tools, TIMEZONE))

    assert f"({TIMEZONE})" in text
    assert CALENDAR_INSTRUCTION in text


def test_no_calendar_instruction_without_a_timezone_or_without_the_tool(
    db_session: Session,
) -> None:
    calendar: list[Tool] = [SearchCalendarTool(tool_id=1, db_session=db_session)]

    assert "timezone parameter" not in _system_text(_prompt(calendar, None))
    assert "timezone parameter" not in _system_text(_prompt([], TIMEZONE))


def test_crm_guidance_is_in_the_prompt_when_a_crm_tool_is_attached(
    db_session: Session,
) -> None:
    crm: list[Tool] = [CrmSearchTool(tool_id=2, db_session=db_session)]

    assert CRM_GUIDANCE in _system_text(_prompt(crm, None))
    assert CRM_GUIDANCE not in _system_text(_prompt([], None))


def test_timezone_survives_a_checkpoint_and_restoration(db_session: Session) -> None:
    """A turn that is resumed from its checkpoint (a server restart, an
    approval, a question) builds its feature from the saved state alone
    (`restore_chat_agent`). The timezone is part of that state, so the resumed
    steps keep the date line and the calendar instruction."""
    llm = ScriptedLLM([Delta(content="done")])

    def feature(timezone: str | None) -> ChatFeature:
        return ChatFeature(
            messages=[],
            tools=[SearchCalendarTool(tool_id=1, db_session=db_session)],
            custom_agent_prompt=None,
            base_system_prompt="You are a helpful assistant.",
            context_files=ExtractedContextFiles(
                file_texts=[],
                image_files=[],
                use_as_search_filter=False,
                total_token_count=0,
                file_metadata=[],
                uncapped_token_count=None,
            ),
            persona=None,
            user_memory_context=None,
            llm=llm,
            timezone=timezone,
        )

    original = feature(TIMEZONE)
    state = original.capture_state().model_dump(mode="json")
    assert state["timezone"] == TIMEZONE
    agent = original.agent(AgentState())
    checkpoint = ExecutionCheckpoint(
        agent_state=agent.state,
        run_state=RunState(
            run_id="suspended-run",
            agent_id=agent.id,
            status=RunStatus.SUSPENDED,
            steps=[],
            progress=RunProgress(
                step_limit=3,
                tools=[tool.definition for tool in agent.tools],
                feature_state=state,
            ),
        ),
    )

    rebuilt = restore_chat_agent(
        checkpoint,
        0,
        llm=llm,
        tools=[SearchCalendarTool(tool_id=1, db_session=db_session)],
        user_identity=None,
        subagent_factory=lambda _depth: lambda: feature(None).agent(AgentState()),
    )

    rebuilt_feature = rebuilt.feature
    assert isinstance(rebuilt_feature, ChatFeature)
    assert rebuilt_feature.timezone == TIMEZONE
    with patch("onyx.chat.prompt_utils.get_company_context", return_value=None):
        run_agent(rebuilt, max_steps=3, messages=[UserMessage(content="Go")])
    [request] = llm.requests
    assert CALENDAR_INSTRUCTION in str(request)
    assert f"({TIMEZONE})" in str(request)
