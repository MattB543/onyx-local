"""The fork's tools in upstream's ranked tool order (#18484).

A chat agent sorts its tools by `Tool.rank` (`onyx/tools/ordering.py`) for
every model family. A tool class without a rank cannot be sorted: the chat
agent of any chat with that tool fails to build. The six CRM tools and
Calendar Search have ranks of their own (`ToolRank.CRM`, `ToolRank.CALENDAR`),
among the built-in tools and before the integrations, and the order never
drops one of them.
"""

from collections.abc import Generator
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from onyx.agents.models import AgentState
from onyx.chat.agent import ChatFeature
from onyx.file_store.models import ExtractedContextFiles
from onyx.llm.model_capabilities import ToolFamily
from onyx.tools.interface import Tool
from onyx.tools.ordering import ToolRank, tool_order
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
from onyx.tools.tool_implementations.memory.memory_tool import MemoryTool
from tests.unit.onyx.agents.fakes import EchoTool, ScriptedLLM

FORK_TOOL_ORDER = [
    "crm_create",
    "crm_get",
    "crm_list",
    "crm_log_interaction",
    "crm_search",
    "crm_update",
    "search_calendar",
]


@pytest.fixture
def db_session() -> Generator[Session, None, None]:
    session = sessionmaker(bind=create_engine("sqlite://"))()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture(autouse=True)
def crm_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Some CRM tools read these settings when built."""
    for module in ("crm_create_tool", "crm_update_tool", "crm_list_tool"):
        path = f"onyx.tools.tool_implementations.crm.{module}"
        monkeypatch.setattr(
            f"{path}.get_allowed_contact_stages",
            lambda _db_session: ["lead"],
            raising=False,
        )
        monkeypatch.setattr(
            f"{path}.get_contact_category_options",
            lambda _db_session: ["Donor"],
            raising=False,
        )


def _fork_tools(db_session: Session) -> list[Tool]:
    """In the order `construct_tools` builds them, which is not the order the
    model reads them in."""
    user_id = str(uuid4())
    return [
        CrmSearchTool(tool_id=1, db_session=db_session),
        CrmCreateTool(tool_id=2, db_session=db_session, user_id=user_id),
        CrmUpdateTool(tool_id=3, db_session=db_session),
        CrmLogInteractionTool(tool_id=4, db_session=db_session, user_id=user_id),
        CrmListTool(tool_id=5, db_session=db_session),
        CrmGetTool(tool_id=6, db_session=db_session),
        SearchCalendarTool(tool_id=7, db_session=db_session),
    ]


def test_fork_tools_have_their_own_ranks_among_the_built_in_tools(
    db_session: Session,
) -> None:
    tools = _fork_tools(db_session)

    assert [tool.rank for tool in tools] == [ToolRank.CRM] * 6 + [ToolRank.CALENDAR]
    # After upstream's built-in tools, before orchestration and integrations.
    assert ToolRank.KNOWLEDGE_GRAPH < ToolRank.CRM < ToolRank.CALENDAR
    assert ToolRank.CALENDAR < ToolRank.SKILLS_LIST < ToolRank.INTEGRATION
    assert [tool.name for tool in sorted(tools, key=tool_order)] == FORK_TOOL_ORDER


@pytest.mark.parametrize("family", list(ToolFamily))
@pytest.mark.parametrize("code_mode", [False, True])
def test_chat_agent_offers_every_fork_tool_in_tool_order(
    db_session: Session, family: ToolFamily, code_mode: bool
) -> None:
    """Through the chat agent itself, for each model family, with code mode
    off and on: the seven tools are offered under their own names, in one
    order, between upstream's built-in tools and the integrations."""
    integration = EchoTool()
    memory = MemoryTool(tool_id=8, llm=MagicMock())
    configured: list[Tool] = [integration, *_fork_tools(db_session), memory]

    with patch("onyx.chat.prompt_utils.get_company_context", return_value=None):
        feature = ChatFeature(
            messages=[],
            tools=configured,
            code_mode=code_mode,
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
            llm=ScriptedLLM([], family=family),
            timezone="America/New_York",
        )
        agent = feature.agent(AgentState())

    offered = [tool.name for tool in feature.application_tools]
    fork_offered = [name for name in offered if name in FORK_TOOL_ORDER]
    assert fork_offered == FORK_TOOL_ORDER
    # The fork tools are direct tools with code mode on too (DIRECT exposure),
    # so the model calls them by these names in both modes.
    start = offered.index(FORK_TOOL_ORDER[0])
    assert offered[start : start + len(FORK_TOOL_ORDER)] == FORK_TOOL_ORDER
    if not code_mode:
        assert offered == [memory.name, *FORK_TOOL_ORDER, integration.name]
    assert feature.timezone == "America/New_York"
    assert agent is not None
