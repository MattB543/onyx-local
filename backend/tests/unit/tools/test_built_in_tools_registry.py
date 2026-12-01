"""Regression test: every custom fork tool stays registered in the built-in
tools registry.

The fork adds six CRM tools plus a Google Calendar search tool on top of
upstream. A future upstream sync could silently drop one of these from
``built_in_tools.py`` (e.g. by reverting a manually-blended import block).
This test fails loudly if any custom tool disappears from either the
``BUILT_IN_TOOL_MAP`` (in-code-id -> class) registry, or stops being
reachable by the name the LLM calls it by. (Upstream removed its
``TOOL_NAME_TO_CLASS`` map when tool names became per model family; the fork
tools have one name each, their class's ``NAME``.)

It also pins the full expected set: upstream's built-in tools beside the
fork's (upstream removed its CodingAgentTool in #18174).
"""

from onyx.tools.built_in_tools import (
    BUILT_IN_TOOL_MAP,
    get_built_in_tool_by_id,
    get_built_in_tool_ids,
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

# The six CRM tools that make up the fork's CRM feature.
CRM_TOOLS = [
    CrmSearchTool,
    CrmCreateTool,
    CrmUpdateTool,
    CrmLogInteractionTool,
    CrmListTool,
    CrmGetTool,
]

# All custom fork tools that the sync must preserve in the registry.
CUSTOM_FORK_TOOLS = CRM_TOOLS + [SearchCalendarTool]


def test_all_six_crm_tools_registered_by_in_code_id() -> None:
    """All six CRM tools appear in BUILT_IN_TOOL_MAP keyed by class name."""
    assert len(CRM_TOOLS) == 6
    for tool_cls in CRM_TOOLS:
        in_code_id = tool_cls.__name__
        assert in_code_id in BUILT_IN_TOOL_MAP, (
            f"{in_code_id} missing from BUILT_IN_TOOL_MAP"
        )
        assert BUILT_IN_TOOL_MAP[in_code_id] is tool_cls
        # Public accessor agrees with the map.
        assert get_built_in_tool_by_id(in_code_id) is tool_cls
        assert in_code_id in get_built_in_tool_ids()


def test_search_calendar_tool_registered_by_in_code_id() -> None:
    """The Google Calendar search tool is registered by class name."""
    in_code_id = SearchCalendarTool.__name__
    assert in_code_id in BUILT_IN_TOOL_MAP
    assert BUILT_IN_TOOL_MAP[in_code_id] is SearchCalendarTool
    assert get_built_in_tool_by_id(in_code_id) is SearchCalendarTool


def test_custom_fork_tools_are_reachable_by_their_llm_facing_name() -> None:
    """Every custom tool is reachable via its LLM-facing name as well.

    The name the LLM uses (e.g. ``crm_search``) is the class's ``NAME``. If a
    custom tool were dropped from BUILT_IN_TOOL_MAP it would also vanish here,
    so this is an independent check on the same guard.
    """
    registered = set(BUILT_IN_TOOL_MAP.values())
    name_to_class = {
        tool_cls.NAME: tool_cls
        for tool_cls in CUSTOM_FORK_TOOLS
        if tool_cls in registered
    }

    assert name_to_class[CrmSearchTool.NAME] is CrmSearchTool
    assert name_to_class[CrmCreateTool.NAME] is CrmCreateTool
    assert name_to_class[CrmUpdateTool.NAME] is CrmUpdateTool
    assert name_to_class[CrmLogInteractionTool.NAME] is CrmLogInteractionTool
    assert name_to_class[CrmListTool.NAME] is CrmListTool
    assert name_to_class[CrmGetTool.NAME] is CrmGetTool
    assert name_to_class[SearchCalendarTool.NAME] is SearchCalendarTool
    assert len(name_to_class) == len(CUSTOM_FORK_TOOLS)


def test_crm_tool_names_are_unique_and_expected() -> None:
    """Guard against two CRM tools colliding on the same LLM-facing name,
    which would make one of them unreachable."""
    names = [tool_cls.NAME for tool_cls in CUSTOM_FORK_TOOLS]
    assert len(names) == len(set(names)), f"duplicate tool names: {names}"
    assert set(names) == {
        "crm_search",
        "crm_create",
        "crm_update",
        "crm_log_interaction",
        "crm_list",
        "crm_get",
        "search_calendar",
    }


def test_registry_is_upstreams_tools_plus_the_fork_tools() -> None:
    """The registry holds upstream's built-in tools and the seven fork tools,
    and nothing else: a sync that drops a tool on either side, or keeps one
    that upstream removed (its CodingAgentTool, #18174), fails here."""
    assert set(BUILT_IN_TOOL_MAP) == {
        "SearchTool",
        "ImageGenerationTool",
        "WebSearchTool",
        "KnowledgeGraphTool",
        "OpenURLTool",
        "PythonTool",
        "FileReaderTool",
        "MemoryTool",
        *(tool_cls.__name__ for tool_cls in CUSTOM_FORK_TOOLS),
    }
    assert "CodingAgentTool" not in BUILT_IN_TOOL_MAP
