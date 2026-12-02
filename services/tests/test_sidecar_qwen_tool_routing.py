"""Sidecar tool routing for crash-prone server templates (issue #2416).

The supervised llama-server build terminates the connection without
bytes when any tools array reaches it with a Qwen template, for
streaming and non-streaming calls alike. Those requests must use the
adapter's text tool path instead of the native tools array.

The routing predicate is exercised directly: ChatGGUF construction
starts the shared backend as a side effect, which unit tests must
not trigger. The daemon acceptance test covers the live path.
"""

from __future__ import annotations

from types import MethodType, SimpleNamespace

from airunner_services.llm.adapters.chat_gguf import ChatGGUF

_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "record_knowledge",
            "description": "Record a fact.",
            "parameters": {"type": "object", "properties": {}},
        },
    }
]


def _adapter(model_path: str, sidecar: bool) -> SimpleNamespace:
    """Return a routing stub shaped like a configured adapter."""
    stub = SimpleNamespace(
        tools=list(_TOOLS),
        tool_choice=None,
        tool_calling_mode="native",
        sidecar_client=object() if sidecar else None,
        model_path=model_path,
    )
    stub._sidecar_qwen_native_tools_unsupported = MethodType(
        ChatGGUF._sidecar_qwen_native_tools_unsupported, stub
    )
    return stub


def test_sidecar_qwen_avoids_native_tools() -> None:
    """Qwen requests on the sidecar route use text tools, not native."""
    adapter = _adapter("/models/Qwen3.5-9B-Q8_0.gguf", sidecar=True)
    assert ChatGGUF._use_native_tool_calling(adapter) is False


def test_in_process_qwen_keeps_native_tools() -> None:
    """Qwen requests on the in-process binding keep native tools."""
    adapter = _adapter("/models/Qwen3.5-9B-Q8_0.gguf", sidecar=False)
    assert ChatGGUF._use_native_tool_calling(adapter) is True


def test_sidecar_non_qwen_keeps_native_tools() -> None:
    """Non-Qwen requests on the sidecar route keep native tools."""
    adapter = _adapter("/models/Llama-3.1-8B-Q8_0.gguf", sidecar=True)
    assert ChatGGUF._use_native_tool_calling(adapter) is True


def test_tool_choice_none_disables_native_tools() -> None:
    """An explicit tool_choice of none disables native tools anywhere."""
    adapter = _adapter("/models/Qwen3.5-9B-Q8_0.gguf", sidecar=True)
    adapter.tool_choice = "none"
    assert ChatGGUF._use_native_tool_calling(adapter) is False
