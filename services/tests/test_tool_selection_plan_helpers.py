"""Unit tests for the tool selection plan extraction helpers.

_resolve_plan_categories and _build_filtered_plan were extracted
to keep _build_tool_selection_plan within the long-function
threshold. These tests pin the category resolution and the
filtered plan assembly.
"""

from unittest.mock import MagicMock

from airunner_services.llm.core.tool_registry import ToolCategory
from airunner_services.llm.managers.mixins.tool_filtering_mixin import (
    ToolFilteringMixin,
)


def _make_obj():
    obj = ToolFilteringMixin.__new__(ToolFilteringMixin)
    obj.logger = MagicMock()
    obj._auto_select_tool_categories = MagicMock(
        return_value=(["search"], "web_search")
    )
    obj._normalize_tool_categories = MagicMock(return_value=["search"])
    obj._tool_manager = MagicMock()
    obj._tool_manager.get_tools_by_categories.return_value = ["t1"]
    obj._restrict_to_forced_tool = MagicMock(side_effect=lambda t, f: t)
    obj._resolve_tool_choice = MagicMock(return_value="auto")
    return obj


def test_resolve_categories_auto_selects():
    obj = _make_obj()
    categories, force = obj._resolve_plan_categories(
        "p", None, None, True, "r1", True
    )
    assert categories == ["search"]
    assert force == "web_search"


def test_resolve_categories_explicit_list_copied():
    obj = _make_obj()
    source = ["search"]
    categories, force = obj._resolve_plan_categories(
        "p", source, "forced", True, None, False
    )
    assert categories == ["search"]
    assert categories is not source
    assert force == "forced"


def test_resolve_categories_none_without_selection():
    obj = _make_obj()
    categories, force = obj._resolve_plan_categories(
        "p", None, None, True, None, False
    )
    assert categories is None
    assert force is None


def test_filtered_plan_builds_and_restricts():
    obj = _make_obj()
    plan = obj._build_filtered_plan(["search"], "web_search", "chat")
    assert list(plan.selected_categories) == ["search"]
    assert plan.force_tool == "web_search"
    assert list(plan.filtered_tools) == ["t1"]
    obj._tool_manager.get_tools_by_categories.assert_called_once()
    obj._resolve_tool_choice.assert_called_once()


def test_filtered_plan_invalid_categories_keep_existing():
    obj = _make_obj()
    obj._normalize_tool_categories.return_value = []
    plan = obj._build_filtered_plan(["bogus"], None, None)
    assert plan.keep_existing_tools is True
    assert plan.effective_categories == []
    obj._tool_manager.get_tools_by_categories.assert_not_called()
