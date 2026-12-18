"""Unit tests for the OpenAI completion extraction helpers.

_make_openai_chat_callback and _assemble_openai_completion were
extracted to keep _openai_chat_non_stream within the
long-function threshold. These tests pin the callback filtering
and the completion assembly.
"""

import json

from types import SimpleNamespace
from unittest.mock import MagicMock

from airunner_services.api.routes.legacy_openai_compat import (
    _assemble_openai_completion,
    _make_openai_chat_callback,
)


def _response(**overrides):
    base = {
        "message": "hi",
        "is_end_of_message": False,
        "is_system_message": False,
        "message_type": "assistant",
        "final_visible_message": None,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def test_callback_ignores_missing_response():
    observer = MagicMock()
    callback = _make_openai_chat_callback(observer)
    callback({"response": None})
    observer.publish.assert_not_called()


def test_callback_skips_system_and_thinking():
    observer = MagicMock()
    callback = _make_openai_chat_callback(observer)
    callback({"response": _response(is_system_message=True)})
    callback({"response": _response(message_type="thinking")})
    observer.publish.assert_not_called()


def test_callback_publishes_text():
    observer = MagicMock()
    callback = _make_openai_chat_callback(observer)
    callback({"response": _response(message="hello")})
    observer.publish.assert_called_once()
    kwargs = observer.publish.call_args[1]
    assert kwargs["text"] == "hello"


def test_callback_backend_error_publishes_failed():
    observer = MagicMock()
    callback = _make_openai_chat_callback(observer)
    callback({"response": _response(message_type="error", message="boom")})
    assert observer.publish.call_args[1]["failed"] is True


def test_assemble_basic_completion():
    events = [
        SimpleNamespace(text="a", tools=[], replace_text=False),
        SimpleNamespace(text="b", tools=[], replace_text=False),
    ]
    body = _assemble_openai_completion("m", "r1", events, "prompt", None)
    assert body["model"] == "m"
    assert body["object"] == "chat.completion"
    assert body["choices"][0]["message"]["content"] == "ab"
    assert body["choices"][0]["finish_reason"] == "stop"


def test_assemble_replace_clears_prior():
    events = [
        SimpleNamespace(text="old", tools=[], replace_text=False),
        SimpleNamespace(text="new", tools=[], replace_text=True),
    ]
    body = _assemble_openai_completion("m", "r1", events, "p", None)
    assert body["choices"][0]["message"]["content"] == "new"


def test_parse_embedded_tool_call_with_nested_arguments():
    """The documented embedded-call format parses with nested args."""
    from airunner_services.api.routes.legacy_openai_compat import (
        _parse_tool_calls_from_response,
    )

    tools = [{"type": "function", "function": {"name": "lookup_train"}}]
    text = (
        '{"tool_call": {"name": "lookup_train", '
        '"arguments": {"route": "R7", "service_date": "2031-04-12"}}}'
    )
    content, calls = _parse_tool_calls_from_response(text, tools)
    assert content is None
    assert len(calls) == 1
    assert calls[0]["function"]["name"] == "lookup_train"
    assert json.loads(calls[0]["function"]["arguments"]) == {
        "route": "R7",
        "service_date": "2031-04-12",
    }


def test_parse_embedded_tool_call_strips_call_keeps_prose():
    """Surrounding prose survives while the call is extracted."""
    from airunner_services.api.routes.legacy_openai_compat import (
        _parse_tool_calls_from_response,
    )

    tools = [{"type": "function", "function": {"name": "a"}}]
    text = 'note {"tool_call": {"name": "a", "arguments": {}}} tail'
    content, calls = _parse_tool_calls_from_response(text, tools)
    assert len(calls) == 1
    assert content == "note  tail"


def test_parse_plain_answer_returns_no_calls():
    """Prose without a call shape returns no tool calls."""
    from airunner_services.api.routes.legacy_openai_compat import (
        _parse_tool_calls_from_response,
    )

    tools = [{"type": "function", "function": {"name": "a"}}]
    content, calls = _parse_tool_calls_from_response("plain answer", tools)
    assert content == "plain answer"
    assert calls == []


def test_format_tools_preserves_enum_and_numeric_bounds():
    """Tool schema prompt formatting includes enum and min/max constraints."""
    from airunner_services.api.routes.legacy_openai_compat import (
        _format_tools_for_prompt,
    )

    tools = [
        {
            "type": "function",
            "function": {
                "name": "convert_units",
                "description": "Convert values.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "from_unit": {
                            "type": "string",
                            "enum": ["km", "mi"],
                        },
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 5,
                        },
                    },
                    "required": ["from_unit"],
                },
            },
        }
    ]
    prompt = _format_tools_for_prompt(tools)
    assert 'allowed values: ["km", "mi"]' in prompt
    assert "min: 1" in prompt
    assert "max: 5" in prompt


def test_parse_ignores_undeclared_tool_name():
    """Calls targeting undeclared tool names are not emitted."""
    from airunner_services.api.routes.legacy_openai_compat import (
        _parse_tool_calls_from_response,
    )

    tools = [{"type": "function", "function": {"name": "lookup_train"}}]
    text = '{"tool_call": {"name": "invented_tool", "arguments": {}}}'
    content, calls = _parse_tool_calls_from_response(text, tools)
    assert calls == []
    assert content == text


def test_parse_flat_tool_call_and_rejects_malformed():
    """Flat {"tool_call": name, "arguments": {...}} parses strictly."""
    from airunner_services.api.routes.legacy_openai_compat import (
        _parse_tool_calls_from_response,
    )

    tools = [{"type": "function", "function": {"name": "search_catalog"}}]
    valid = (
        '{"tool_call": "search_catalog", '
        '"arguments": {"query": "lichen illustrations", "limit": 3}}'
    )
    content, calls = _parse_tool_calls_from_response(valid, tools)
    assert content is None
    assert len(calls) == 1
    assert calls[0]["function"]["name"] == "search_catalog"
    assert json.loads(calls[0]["function"]["arguments"]) == {
        "query": "lichen illustrations",
        "limit": 3,
    }

    malformed = '{"tool_call": "search_catalog", "arguments": {"query": "x"}'
    m_content, m_calls = _parse_tool_calls_from_response(malformed, tools)
    assert m_calls == []
    assert m_content == malformed
