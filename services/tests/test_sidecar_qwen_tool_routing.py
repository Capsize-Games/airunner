"""Sidecar tool routing for crash-prone server templates (issue #2416).

The supervised llama-server build terminates the connection without
bytes when a Qwen-templated request carries tool content in any
form: a native tools array, or tool-call JSON embedded in the
prompt text. Those requests must carry no tool content at all.

The routing predicate is exercised directly: ChatGGUF construction
starts the shared backend as a side effect, which unit tests must
not trigger. The daemon acceptance test covers the live path.
"""

from __future__ import annotations

from types import MethodType, SimpleNamespace

from airunner_services.llm.adapters.chat_gguf import ChatGGUF
from airunner_services.llm.adapters import chat_gguf_prompt_messages as prompts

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
    stub._sidecar_qwen_omit_tools = MethodType(
        ChatGGUF._sidecar_qwen_omit_tools, stub
    )
    return stub


def test_sidecar_qwen_avoids_native_tools() -> None:
    """Qwen requests on the sidecar route carry no native tools."""
    adapter = _adapter("/models/Qwen3.5-9B-Q8_0.gguf", sidecar=True)
    assert ChatGGUF._use_native_tool_calling(adapter) is False


def test_sidecar_qwen_skips_tool_instructions() -> None:
    """Qwen requests on the sidecar route carry no tool text either."""
    adapter = _adapter("/models/Qwen3.5-9B-Q8_0.gguf", sidecar=True)
    assert (
        prompts._should_inject_tool_instructions(adapter, False, False)
        is False
    )
    assert (
        prompts._needs_tool_system_message(adapter, False, False) is False
    )


def test_sidecar_non_qwen_keeps_tool_instructions() -> None:
    """Injection gates stay open for other models on the sidecar."""
    adapter = _adapter("/models/Llama-3.1-8B-Q8_0.gguf", sidecar=True)
    assert (
        prompts._should_inject_tool_instructions(adapter, False, False)
        is True
    )
    assert (
        prompts._needs_tool_system_message(adapter, False, False) is True
    )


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
