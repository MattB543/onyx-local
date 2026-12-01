"""Fork additions to the chat system prompt under the shared runtime: the
user's timezone (date line and the calendar-tool instruction) and the CRM
guidance. `ChatAgent` builds its prompt with `build_chat_prompt` on every
step, passing the timezone of the request."""

from collections.abc import Generator
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from onyx.chat.models import ChatPrompt
from onyx.chat.prompt_utils import build_chat_prompt
from onyx.file_store.models import ExtractedContextFiles
from onyx.prompts.tool_prompts import CRM_GUIDANCE
from onyx.tools.interface import Tool
from onyx.tools.tool_implementations.calendar.search_calendar_tool import (
    SearchCalendarTool,
)
from onyx.tools.tool_implementations.crm.crm_search_tool import CrmSearchTool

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
            ran_image_gen=False,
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
