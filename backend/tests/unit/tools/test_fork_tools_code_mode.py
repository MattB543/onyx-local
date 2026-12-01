"""The fork's tools under upstream's code mode (`CODE_MODE_ENABLED`).

Every tool must say how code mode offers it (`Tool.code_mode_exposure` is
abstract), or the tool cannot be built at all. The CRM tools and Calendar
Search are DIRECT: with code mode on they stay tools of their own beside
`execute_code`, so they are called and shown as they are without code mode.
"""

from collections.abc import Generator
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from onyx.llm.model_capabilities import ToolFamily
from onyx.tools.interface import Tool
from onyx.tools.models import CodeModeExposure
from onyx.tools.tool_implementations.calendar.search_calendar_tool import (
    SearchCalendarTool,
)
from onyx.tools.tool_implementations.code_mode.code_mode_tool import with_code_mode
from onyx.tools.tool_implementations.code_mode.shapes import (
    CODE_MODE_SHAPES,
    CodeModeShape,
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


@pytest.fixture
def db_session() -> Generator[Session, None, None]:
    session = sessionmaker(bind=create_engine("sqlite://"))()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture(autouse=True)
def crm_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Some CRM tools read these settings when built; a module that does not
    import one of them is left as it is."""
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


def test_every_fork_tool_is_built_and_is_direct(db_session: Session) -> None:
    tools = _fork_tools(db_session)

    assert len(tools) == 7
    assert {tool.code_mode_exposure for tool in tools} == {CodeModeExposure.DIRECT}


def test_no_fork_tool_asks_for_approval_and_names_are_unchanged(
    db_session: Session,
) -> None:
    """Upstream gates a tool call on the user's approval when the tool has an
    approval scope (#17809; MCP tools get one). A fork tool has none, so its
    calls never pause a turn: not in a browser chat, and not in the headless
    email-to-CRM turn, where nobody could answer.

    The names are what the citations, the result packets, the prompt guidance,
    the web renderers and saved chats key on; upstream now qualifies the names
    of external tools only (#17663)."""
    tools = _fork_tools(db_session)

    assert [tool.name for tool in tools] == [
        "crm_search",
        "crm_create",
        "crm_update",
        "crm_log_interaction",
        "crm_list",
        "crm_get",
        "search_calendar",
    ]
    for tool in tools:
        assert tool.approval is None
        agent_tool = tool.bind(MagicMock())
        assert not agent_tool.approval_required
        # The model sees the tool under its own name, with its own schema.
        assert agent_tool.definition.name == tool.name
        assert agent_tool.definition == tool.tool_definition()


# Upstream names the code mode tools per model family (#18574); the fork
# tools must behave the same under each.
SHAPES = [CODE_MODE_SHAPES[family] for family in ToolFamily]


@pytest.mark.parametrize("shape", SHAPES)
def test_code_mode_alone_changes_nothing_for_fork_tools(
    db_session: Session, shape: CodeModeShape
) -> None:
    tools = _fork_tools(db_session)

    offered, cells = with_code_mode(tools, shape)

    # No tool became a function of a program, so there is no `execute_code`.
    assert offered == tools
    assert cells is None


@pytest.mark.parametrize("shape", SHAPES)
def test_fork_tools_stay_beside_execute_code(
    db_session: Session, shape: CodeModeShape
) -> None:
    fork_tools = _fork_tools(db_session)
    memory = MemoryTool(tool_id=8, llm=MagicMock())

    offered, cells = with_code_mode([*fork_tools, memory], shape)

    assert cells is not None
    names = [tool.name for tool in offered]
    assert names == [
        *(tool.name for tool in fork_tools),
        shape.run_name,
        shape.wait_name,
    ]
    # Only upstream's tool became a function of the program.
    functions = [inner for tool in offered for inner in tool.inner_tools]
    assert functions == [memory]
