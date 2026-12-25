"""Tests for ReAct tool calls whose arguments end with a nested object.

The one-sided brace repair ran on payloads that were already valid, so it
removed a closing brace from ``{"params": {"keep": 3}}`` and the tool call
was dropped.
"""

from __future__ import annotations

import logging
from typing import Any

import pytest

from airunner_services.llm.adapters.chat_gguf_tool_parsing_mixin import (
    ChatGGUFToolParsingMixin,
)


class _Adapter(ChatGGUFToolParsingMixin):
    tool_calling_mode = "react"
    logger = logging.getLogger(__name__)


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ('{"params": {"keep": 3}}', {"params": {"keep": 3}}),
        ('{"params": {}}', {"params": {}}),
        ('{"a": {"b": {"c": 1}}}', {"a": {"b": {"c": 1}}}),
        ('{{"params": {"keep": 3}}}', {"params": {"keep": 3}}),
        # Doubled braces are still repaired.
        ('{{"query": "cats"}}', {"query": "cats"}),
        ('{"query": "cats"}}', {"query": "cats"}),
        ('{{"query": "cats"}', {"query": "cats"}),
    ],
)
def test_react_tool_call_arguments(
    payload: str, expected: dict[str, Any]
) -> None:
    """Nested objects survive and doubled braces are still repaired."""
    content = f"Action: schedule_task\nAction Input: {payload}"
    calls, _ = _Adapter()._extract_tool_calls(content)
    assert [call["args"] for call in calls] == [expected]
