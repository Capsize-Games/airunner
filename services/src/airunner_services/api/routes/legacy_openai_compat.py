"""OpenAI-compatible endpoints served by the versioned FastAPI surface.

These routes reproduce the product-facing OpenAI compatibility surface that
previously lived in the retired ``BaseHTTPRequestHandler`` server and its
``legacy_openai_*`` handlers, so BYOK clients (e.g. VS Code Copilot) can keep
pointing at AIRunner.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from typing import Any, Callable, List

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from airunner_common.contract_enums import LLMActionType
from airunner_services.llm.llm_request import LLMRequest
from airunner_common.settings import AIRUNNER_LOG_LEVEL
from airunner_services.utils.application import get_logger

from .legacy_llm_compat import ensure_llm_model_loaded
from .legacy_llm_helpers import failed_runtime_response
from .legacy_llm_observer import (
    LegacyCompletionObserver,
    cancel_owned_llm_request,
)

router = APIRouter()
logger = get_logger(__name__, AIRUNNER_LOG_LEVEL)

_TOOL_CALL_OPENER = re.compile(
    r'\{[\s]*"tool_call"[\s]*:',
    re.DOTALL,
)


def _balanced_tool_call_spans(text: str) -> list[tuple[int, int]]:
    """Return (start, end) spans of balanced {"tool_call": {...}} objects.

    The previous single-regex extractor stopped at the first inner
    closing brace, so the documented embedded-call format never parsed.
    Brace counting honors JSON string escapes.
    """
    spans: list[tuple[int, int]] = []
    for opener in _TOOL_CALL_OPENER.finditer(text):
        depth = 0
        in_string = False
        escaped = False
        end = None
        for index in range(opener.start(), len(text)):
            char = text[index]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
                continue
            if char == '"':
                in_string = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    end = index + 1
                    break
        if end is not None:
            spans.append((opener.start(), end))
    return spans


# ---------------------------------------------------------------------------
# /v1/models
# ---------------------------------------------------------------------------


@router.get("/v1/models")
def openai_models() -> dict[str, Any]:
    """Handle the OpenAI /v1/models endpoint."""
    return {
        "object": "list",
        "data": [
            {
                "id": "airunner",
                "object": "model",
                "created": 1700000000,
                "owned_by": "airunner",
                "permission": [],
                "root": "airunner",
                "parent": None,
            }
        ],
    }


# ---------------------------------------------------------------------------
# Tool-call formatting helpers
# ---------------------------------------------------------------------------


def _extract_prompt_and_system(
    messages: list[dict[str, Any]],
) -> tuple[str, str]:
    """Return the prompt transcript and latest system prompt.

    Single-turn requests pass the user text verbatim; multi-turn histories
    render prior user/assistant exchanges so stateless OpenAI clients keep
    conversation context.
    """
    system_parts: list[str] = []
    turns: list[tuple[str, str]] = []
    for message in messages:
        role = str(message.get("role", "user")).strip().lower()
        content = str(message.get("content") or "").strip()
        if role == "system":
            if content:
                system_parts.append(content)
            continue
        if content:
            turns.append((role, content))
    system_prompt = "\n\n".join(system_parts)
    if not turns:
        return "", system_prompt
    if len(turns) == 1 and turns[0][0] == "user":
        return turns[0][1], system_prompt
    lines = [
        f"{'Assistant' if role == 'assistant' else 'User'}: {text}"
        for role, text in turns
    ]
    return "\n\n".join(lines), system_prompt


def _format_param_constraints(info: dict[str, Any]) -> str:
    """Return compact schema constraint text for one tool parameter."""
    parts: list[str] = []
    if isinstance(info.get("enum"), list) and info["enum"]:
        parts.append(f"allowed values: {json.dumps(info['enum'])}")
    if "minimum" in info:
        parts.append(f"min: {info['minimum']}")
    if "maximum" in info:
        parts.append(f"max: {info['maximum']}")
    if "default" in info:
        parts.append(f"default: {json.dumps(info['default'])}")
    description = str(info.get("description") or "").strip()
    if description:
        parts.append(description)
    return "; ".join(parts)


def _tool_description_lines(tool: dict[str, Any]) -> list[str]:
    """Return formatted prompt lines for one function tool definition."""
    if tool.get("type") != "function":
        return []
    function = tool.get("function", {})
    name = function.get("name", "")
    desc = function.get("description", "")
    lines = [f"\n**{name}**: {desc}"]
    parameters = function.get("parameters", {})
    properties = parameters.get("properties") or {}
    if not properties:
        return lines
    required_names = set(parameters.get("required") or [])
    lines.append("  Parameters:")
    for param_name, info in properties.items():
        param_type = info.get("type", "any")
        req = " (required)" if param_name in required_names else " (optional)"
        detail = _format_param_constraints(info)
        suffix = f" - {detail}" if detail else ""
        lines.append(f"    - {param_name}: {param_type}{req}{suffix}")
    return lines


def _format_tools_for_prompt(tools: list[dict[str, Any]]) -> str:
    """Render OpenAI-style tool definitions into prompt instructions."""
    if not tools:
        return ""
    lines = ["You have access to the following tools:"]
    for tool in tools:
        lines.extend(_tool_description_lines(tool))
    lines.extend(
        [
            "\nTo use a tool, respond ONLY with one valid JSON object in "
            "this exact format:",
            '{"tool_call": "tool_name", "arguments": {"arg1": "value1"}}',
            "\nTool usage rules:",
            "- Call a matching tool when the request asks to look up, "
            "search, convert, or calculate something.",
            "- Do NOT call any tool if the user explicitly asks not to use "
            "a tool, asks to answer directly/mentally, or provides all "
            "needed facts in the message.",
            "- Follow parameter schemas strictly: use exact allowed enum "
            "values, stay within min/max bounds, and preserve exact "
            "phrasing from the user's request.",
            "- If no tool is needed, reply directly in plain text.",
        ]
    )
    return "\n".join(lines)


def _enhance_system_prompt(
    system_prompt: str, tools: list[dict[str, Any]]
) -> str:
    """Append tool descriptions to the system prompt when provided."""
    if not tools:
        return system_prompt
    sections = [section for section in [system_prompt, _format_tools_for_prompt(tools)] if section]
    return "\n\n".join(sections)


def _build_tool_call_entry(
    payload: Any,
    allowed_names: set[str] | None = None,
) -> dict[str, Any] | None:
    """Validate and wrap one decoded tool-call payload dict."""
    if not isinstance(payload, dict):
        return None
    name = payload.get("name", "")
    arguments = payload.get("arguments", {})
    if (
        not isinstance(name, str)
        or not name
        or not isinstance(arguments, dict)
    ):
        return None
    if allowed_names is not None and name not in allowed_names:
        return None
    return {
        "id": f"call_{uuid.uuid4().hex[:8]}",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def _parsed_tool_call_match(
    match: str,
    allowed_names: set[str] | None = None,
) -> dict[str, Any] | None:
    """Return one parsed tool-call entry from a strict JSON snippet."""
    try:
        parsed = json.loads(match)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    tool_call = parsed.get("tool_call")
    if isinstance(tool_call, str):
        payload = {"name": tool_call, "arguments": parsed.get("arguments", {})}
    else:
        payload = tool_call
    return _build_tool_call_entry(payload, allowed_names)


def _extract_embedded_tool_calls(
    text: str,
    allowed_names: set[str] | None,
) -> tuple[list[tuple[int, int]], list[dict[str, Any]]]:
    """Extract valid {"tool_call": ...} spans and entries."""
    spans: list[tuple[int, int]] = []
    calls: list[dict[str, Any]] = []
    for start, end in _balanced_tool_call_spans(text):
        entry = _parsed_tool_call_match(text[start:end], allowed_names)
        if entry is not None:
            spans.append((start, end))
            calls.append(entry)
    return spans, calls


def _parse_tool_calls_from_response(
    response_text: str | None,
    tools: list[dict[str, Any]] | None,
) -> tuple[str | None, list[dict[str, Any]]]:
    """Extract tool calls from model text and strip them from content."""
    if not tools or not response_text:
        return response_text, []
    allowed = {
        str(tool.get("function", {}).get("name") or "")
        for tool in tools
        if isinstance(tool, dict)
    } - {""}
    spans, tool_calls = _extract_embedded_tool_calls(
        response_text, allowed or None
    )
    if not tool_calls:
        return response_text, []
    remaining = response_text
    for start, end in sorted(spans, reverse=True):
        remaining = remaining[:start] + remaining[end:]
    return remaining.strip() or None, tool_calls


def _build_usage(prompt: str, completion: str) -> dict[str, int]:
    """Return the OpenAI-style token usage payload."""
    return {
        "prompt_tokens": len(prompt) // 4,
        "completion_tokens": len(completion) // 4,
        "total_tokens": (len(prompt) + len(completion)) // 4,
    }


def _chunk_id(request_id: str) -> str:
    """Return the OpenAI-style chunk id for one request."""
    return f"chatcmpl-{request_id[:8]}"


def _build_openai_request(
    data: dict[str, Any],
    prompt: str,
    system_prompt: str,
    tools: list[dict[str, Any]],
) -> LLMRequest:
    """Create the internal LLM request for one OpenAI chat completion."""
    from .legacy_sampling_bounds import clamp_max_tokens, clamp_temperature

    enhanced_prompt = _enhance_system_prompt(system_prompt, tools)
    llm_request = LLMRequest()
    llm_request.temperature = clamp_temperature(data.get("temperature"))
    llm_request.max_new_tokens = clamp_max_tokens(data.get("max_tokens"))
    # Serve the model the way a real OpenAI-compatible server does:
    # only the caller's own messages, no default companion-chatbot
    # persona, no mood/datetime/style/memory injection, and no tool
    # categories forced in behind the caller's back.
    llm_request.raw_mode = True
    if enhanced_prompt:
        llm_request.system_prompt = enhanced_prompt
    llm_request.use_memory = False
    # Caller-supplied tools are handled entirely via the prompt-
    # injection + _parse_tool_calls_from_response mechanism above, not
    # the desktop app's internal tool_categories system. Binding the
    # internal 26-tool set here (tool_categories=None) confused the
    # model into degenerate output when it was never told about those
    # tools' existence via the (external-tools-only) prompt.
    llm_request.tool_categories = []
    return llm_request


def _dispatch_request(
    app,
    prompt: str,
    llm_request: LLMRequest,
    request_id: str,
    callback: Callable[[dict[str, Any]], None],
) -> None:
    """Dispatch one LLM chat request through the service API."""
    app.llm.send_request(
        prompt=prompt,
        action=LLMActionType.CHAT,
        llm_request=llm_request,
        request_id=request_id,
        callback=callback,
        # The OpenAI API has no concept of TTS. Leaving this at its
        # do_tts_reply=True default silently selects the
        # "combined_tts" GGUF runtime profile for a plain text
        # completion request, which uses different generation/stop
        # handling than the "default" profile.
        do_tts_reply=False,
    )


# ---------------------------------------------------------------------------
# Streaming response builders
# ---------------------------------------------------------------------------


def _content_chunk(model: str, request_id: str, message: str) -> dict[str, Any]:
    """Return one streaming content chunk payload."""
    return {
        "id": _chunk_id(request_id),
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
        "choices": [{
            "index": 0,
            "delta": {"content": message},
            "finish_reason": None,
        }],
    }


def _tool_call_chunk(
    model: str, request_id: str, tool_calls: list[dict[str, Any]]
) -> dict[str, Any]:
    """Return one streaming tool-call chunk payload."""
    return {
        "id": _chunk_id(request_id),
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
        "choices": [{
            "index": 0,
            "delta": {"tool_calls": tool_calls},
            "finish_reason": "tool_calls",
        }],
    }


def _stop_chunk(model: str, request_id: str) -> dict[str, Any]:
    """Return one terminal stop chunk payload."""
    return {
        "id": _chunk_id(request_id),
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
        "choices": [{
            "index": 0,
            "delta": {},
            "finish_reason": "stop",
        }],
    }


def _sse_line(payload: dict[str, Any]) -> bytes:
    """Return one SSE payload line."""
    return f"data: {json.dumps(payload)}\n\n".encode("utf-8")


def _openai_error_frame(reason: str) -> bytes:
    """Return one SSE error payload for a stream failure."""
    message = "Request timeout" if reason == "timeout" else (
        "Response exceeded the configured output limit"
        if reason == "overflow"
        else "LLM generation failed"
    )
    return _sse_line({"error": {"message": message}})


def _make_openai_stream_callback(
    observer, model, request_id, tools, accumulated_response
):
    """Build the callback that publishes one streaming chat update."""

    def callback(data: dict[str, Any]) -> None:
        """Publish one streaming OpenAI chat update."""
        response = data.get("response")
        if response is None:
            return
        if failed_runtime_response(response):
            observer.publish(
                payload=_openai_error_frame("backend_error"),
                terminal=True,
                failed=True,
                failure_reason="backend_error",
            )
            return
        if getattr(response, "is_system_message", False):
            return
        # "thinking"-type events carry the model's chain-of-thought, not
        # the visible reply — including them (and, worse, treating a
        # thinking-phase is_end_of_message as the whole response being
        # done) truncates the reply right at the thinking/answer
        # boundary, before the actual answer has even been generated.
        if getattr(response, "message_type", None) == "thinking":
            return
        accumulated_response.append(response.message)
        if response.is_end_of_message:
            final_visible = getattr(response, "final_visible_message", None)
            full_text = final_visible or "".join(accumulated_response)
            content, tool_calls = _parse_tool_calls_from_response(full_text, tools)
            if tool_calls:
                payload = _sse_line(
                    _tool_call_chunk(model, request_id, tool_calls)
                ) + b"data: [DONE]\n\n"
            else:
                payload = _sse_line(_stop_chunk(model, request_id)) + b"data: [DONE]\n\n"
            observer.publish(payload=payload, terminal=True)
            return
        observer.publish(
            payload=_sse_line(_content_chunk(model, request_id, response.message)),
            text=response.message or "",
        )

    return callback


def _openai_chat_stream(
    app,
    prompt: str,
    model: str,
    llm_request: LLMRequest,
    request_id: str,
    tools: list[dict[str, Any]] | None,
):
    """Yield one streaming OpenAI chat completion."""
    accumulated_response: List[str] = []

    observer = LegacyCompletionObserver(
        request_id,
        _openai_error_frame,
        cancel=lambda: cancel_owned_llm_request(app, request_id),
    )
    callback = _make_openai_stream_callback(
        observer, model, request_id, tools, accumulated_response
    )

    observer.start_dispatch(
        lambda cb: _dispatch_request(app, prompt, llm_request, request_id, cb),
        callback,
    )
    try:
        while True:
            event = observer.next_event(timeout=0.25)
            if event is None:
                continue
            if event.payload:
                yield event.payload
            if event.terminal:
                return
    finally:
        observer.close()


def _completion_message(
    full_response: str,
    content: str | None,
    tool_calls: list[dict[str, Any]],
) -> dict[str, Any]:
    """Return the assistant message payload for a completion response."""
    message: dict[str, Any] = {"role": "assistant", "content": full_response}
    if tool_calls:
        message["content"] = content
        message["tool_calls"] = tool_calls
    return message


def _openai_chat_non_stream(
    app,
    prompt: str,
    model: str,
    llm_request: LLMRequest,
    request_id: str,
    tools: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """Return one non-streaming OpenAI chat completion."""
    observer = LegacyCompletionObserver(
        request_id,
        lambda reason: _sse_line(
            {
                "error": {
                    "message": "Request timeout"
                    if reason == "timeout"
                    else "LLM generation failed"
                }
            }
        ),
        cancel=lambda: cancel_owned_llm_request(app, request_id),
    )
    callback = _make_openai_chat_callback(observer)

    observer.start_dispatch(
        lambda cb: _dispatch_request(app, prompt, llm_request, request_id, cb),
        callback,
    )
    try:
        events = observer.collect()
    finally:
        observer.close()
    if events[-1].failed:
        if events[-1].failure_reason == "timeout":
            raise HTTPException(status_code=504, detail="Request timeout")
        raise HTTPException(status_code=500, detail="LLM generation failed")

    return _assemble_openai_completion(
        model, request_id, events, prompt, tools
    )


def _assemble_openai_completion(model, request_id, events, prompt, tools):
    """Assemble collected events into the OpenAI completion body."""
    complete_message: List[str] = []
    for event in events:
        if event.replace_text:
            complete_message.clear()
        if event.text:
            complete_message.append(event.text)
    full_response = "".join(complete_message)
    content, tool_calls = _parse_tool_calls_from_response(full_response, tools)
    return {
        "id": _chunk_id(request_id),
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{
            "index": 0,
            "message": _completion_message(full_response, content, tool_calls),
            "finish_reason": "tool_calls" if tool_calls else "stop",
        }],
        "usage": _build_usage(prompt, full_response),
    }


def _make_openai_chat_callback(observer):
    """Build the callback that publishes one non-streaming OpenAI update."""

    def callback(data: dict[str, Any]) -> None:
        """Publish one non-streaming OpenAI chat update."""
        response = data.get("response")
        if response is None:
            return
        if failed_runtime_response(response):
            observer.publish(
                terminal=True,
                failed=True,
                failure_reason="backend_error",
            )
            return
        if getattr(response, "is_system_message", False):
            return
        # "thinking"-type events carry the model's chain-of-thought, not
        # the visible reply — including them (and, worse, treating a
        # thinking-phase is_end_of_message as the whole response being
        # done) truncates the reply right at the thinking/answer
        # boundary, before the actual answer has even been generated.
        if getattr(response, "message_type", None) == "thinking":
            return
        final_visible = getattr(response, "final_visible_message", None)
        observer.publish(
            text=final_visible if final_visible else (response.message or ""),
            terminal=bool(response.is_end_of_message),
            replace_text=bool(final_visible),
        )

    return callback


# ---------------------------------------------------------------------------
# /v1/chat/completions
# ---------------------------------------------------------------------------


@router.post("/v1/chat/completions", response_model=None)
def openai_chat_completions(body: dict, req: Request) -> dict[str, Any] | StreamingResponse:
    """Handle OpenAI /v1/chat/completions requests."""
    app = ensure_llm_model_loaded(req)
    messages = body.get("messages", [])
    if not messages:
        raise HTTPException(status_code=400, detail="messages is required")
    prompt, system_prompt = _extract_prompt_and_system(messages)
    tools = body.get("tools", [])
    model = body.get("model", "airunner")
    llm_request = _build_openai_request(body, prompt, system_prompt, tools)
    request_id = str(uuid.uuid4())

    if body.get("stream", False):
        return StreamingResponse(
            _openai_chat_stream(app, prompt, model, llm_request, request_id, tools),
            media_type="text/event-stream",
        )
    return _openai_chat_non_stream(app, prompt, model, llm_request, request_id, tools)
