"""The fork's tools through `construct_tools`, the way a chat turn builds them.

Upstream reworks `tool_constructor.py` often (the last time for the
integration tables, #17794: the built tools moved from a dict by tool id to a
list, and MCP and OpenAPI tools moved out to `onyx.integrations`). The CRM and
Calendar branches sit in the middle of that function, where a sync can drop or
strand them with no conflict. The other tool tests build the tools directly,
so only this one fails when a turn would get no CRM tool.
"""

from typing import cast
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from onyx.context.search.models import PersonaSearchInfo
from onyx.db.models import User
from onyx.integrations.models import ApprovalMode
from onyx.llm.interfaces import LLM
from onyx.tools.constants import (
    ASK_USER_QUESTION_TOOL_NAME,
    POSTGRES_TOOL_NAME,
    REQUEST_USER_INPUT_TOOL_NAME,
)
from onyx.tools.models import PersonaToolConfiguration, ToolConfiguration
from onyx.tools.tool_constructor import CustomToolConfig, construct_tools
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

CONSTRUCTOR = "onyx.tools.tool_constructor"

# Tool row id -> the tool that the row names (`tool.in_code_tool_id`).
FORK_TOOLS = {
    11: CrmSearchTool,
    12: CrmCreateTool,
    13: CrmUpdateTool,
    14: CrmLogInteractionTool,
    15: CrmListTool,
    16: CrmGetTool,
    17: SearchCalendarTool,
}
FORK_TOOL_NAMES = {
    11: "crm_search",
    12: "crm_create",
    13: "crm_update",
    14: "crm_log_interaction",
    15: "crm_list",
    16: "crm_get",
    17: "search_calendar",
}


def _configuration() -> PersonaToolConfiguration:
    return PersonaToolConfiguration(
        persona_id=42,
        persona_name="CRM",
        tools=[
            ToolConfiguration(
                id=tool_id,
                name=tool_class.__name__,
                description=None,
                display_name=None,
                in_code_tool_id=tool_class.__name__,
                enabled=True,
            )
            for tool_id, tool_class in FORK_TOOLS.items()
        ],
        search=PersonaSearchInfo(
            document_set_names=[],
            search_start_date=None,
            attached_document_ids=[],
            hierarchy_node_ids=[],
        ),
    )


@pytest.fixture(autouse=True)
def crm_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Some CRM tools read these settings when they are built."""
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


@pytest.mark.parametrize(
    "approval_mode",
    [ApprovalMode.INTERACTIVE, ApprovalMode.NO_APPROVER],
    ids=["browser chat", "headless email-to-CRM turn"],
)
def test_a_turn_gets_all_seven_fork_tools(approval_mode: ApprovalMode) -> None:
    user = cast(User, MagicMock(spec=User, id=uuid4(), is_anonymous=False))
    integration_tools = MagicMock(return_value=[])
    with (
        patch(f"{CONSTRUCTOR}.get_current_search_settings"),
        patch(f"{CONSTRUCTOR}.get_default_document_index"),
        patch(f"{CONSTRUCTOR}.build_integration_chat_tools", integration_tools),
        # Each fork tool is offered when its schema (and, for Calendar
        # Search, a connector) exists; that is a database question.
        patch.object(CrmSearchTool, "is_available", return_value=True),
        patch.object(CrmCreateTool, "is_available", return_value=True),
        patch.object(CrmUpdateTool, "is_available", return_value=True),
        patch.object(CrmLogInteractionTool, "is_available", return_value=True),
        patch.object(CrmListTool, "is_available", return_value=True),
        patch.object(CrmGetTool, "is_available", return_value=True),
        patch.object(SearchCalendarTool, "is_available", return_value=True),
    ):
        tools = construct_tools(
            configuration=_configuration(),
            user=user,
            llm=cast(LLM, MagicMock(spec=LLM)),
            # A preference since upstream #18283 (`user_preferences`), which
            # the caller reads and passes in.
            enable_memory_tool=False,
            db_session=cast(Session, MagicMock(spec=Session)),
            custom_tool_config=CustomToolConfig(chat_session_id=uuid4()),
            approval_mode=approval_mode,
        )

    # Each row built its own tool, with the row's id and the tool's name.
    assert {tool.id: type(tool) for tool in tools} == FORK_TOOLS
    assert {tool.id: tool.name for tool in tools} == FORK_TOOL_NAMES
    # No fork tool has an approval scope or belongs to an integration, so no
    # mode can block one or make it wait for a person.
    assert all(tool.approval is None for tool in tools)
    assert all(tool.integration_action is None for tool in tools)

    # Upstream's `postgres_query` joins only a turn that has internal search,
    # and the question tool is never built here (the chat agent adds it).
    names = {tool.name for tool in tools}
    assert POSTGRES_TOOL_NAME not in names
    assert not names & {ASK_USER_QUESTION_TOOL_NAME, REQUEST_USER_INPUT_TOOL_NAME}

    # The turn's mode reaches the integrations, which is where it decides
    # what an Ask action does.
    (request,) = integration_tools.call_args.args[2:]
    assert request.approval_mode is approval_mode
    assert request.persona_id == 42
