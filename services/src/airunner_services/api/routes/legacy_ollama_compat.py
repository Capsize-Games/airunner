"""Ollama-compatible endpoints served by the versioned FastAPI surface.

These routes reproduce the product-facing Ollama compatibility surface that
previously lived in the retired ``BaseHTTPRequestHandler`` server and its
``legacy_ollama_*`` handlers, so VS Code / Continue.dev and other Ollama
clients can keep pointing at AIRunner.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, Callable, List

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from airunner_common.contract_enums import LLMActionType
from airunner_common.settings import AIRUNNER_LOG_LEVEL
from airunner_services.database.models.llm_generator_settings import (
    LLMGeneratorSettings,
)
from airunner_services.downloads.service import ProviderDownloadDisabled
from airunner_services.llm.llm_request import LLMRequest
from airunner_services.llm.provider_config import LLMProviderConfig
from airunner_services.utils.application import get_logger

from .legacy_llm_compat import _lifecycle_service
from .legacy_llm_compat import ensure_llm_model_loaded
from .legacy_llm_compat import is_llm_model_loaded
from .legacy_llm_helpers import failed_runtime_response
from .legacy_llm_observer import (
    LegacyCompletionObserver,
    cancel_owned_llm_request,
)
from .legacy_llm_stream_helpers import response_usage
from .ollama_embedding_helpers import handle_ollama_embedding_async
from .ollama_model_helpers import ollama_show_metadata
from .ollama_model_helpers import ollama_show_unknown_metadata
from .ollama_model_helpers import resolve_ollama_model
from .ollama_pull_helpers import stream_ollama_pull
from .ollama_pull_helpers import wait_for_ollama_pull
from .ollama_runtime_metadata import build_ollama_runtime_metadata
from .ollama_runtime_metadata import metadata_from_loaded_manager

router = APIRouter()
logger = get_logger(__name__, AIRUNNER_LOG_LEVEL)


# ---------------------------------------------------------------------------
# Model metadata helpers
# ---------------------------------------------------------------------------


def configured_model_basename() -> str:
    """Return the basename of the configured model path, if any."""
    try:
        settings = LLMGeneratorSettings.objects.first()
        if settings and settings.model_version:
            return os.path.basename(settings.model_version)
    except Exception as exc:
        logger.debug("Could not get model settings: %s", exc)
    return ""


def _created_at() -> str:
    """Return the formatted Ollama timestamp."""
    return time.strftime("%Y-%m-%dT%H:%M:%S.000000Z", time.gmtime())


def _usage_count(usage: dict[str, Any] | None, key: str) -> int:
    """Return a provider-reported nonnegative token count or unknown zero."""
    value = usage.get(key) if isinstance(usage, dict) else None
    if isinstance(value, bool):
        return 0
    try:
        count = int(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    return count if count >= 0 else 0


def _ollama_timings(
    start_time: float,
    usage: dict[str, Any] | None = None,
) -> dict[str, int]:
    """Return elapsed wall time and provider-reported usage, if available."""
    duration_ns = max(0, int((time.monotonic() - start_time) * 1e9))
    return {
        "total_duration": duration_ns,
        # AIRunner does not currently expose model-load or phase timing data.
        "load_duration": 0,
        "prompt_eval_count": _usage_count(usage, "prompt_tokens"),
        "prompt_eval_duration": 0,
        "eval_count": _usage_count(usage, "completion_tokens"),
        "eval_duration": 0,
    }


def _active_model_manager(req: Request):
    """Return the initialized manager without triggering model creation."""
    app = getattr(req.app.state, "airunner_app", None)
    lifecycle = _lifecycle_service(req)
    worker = getattr(lifecycle, "llm_generate_worker", None)
    if worker is None and app is not None:
        manager = getattr(app, "_worker_manager", None)
        worker = getattr(manager, "_llm_generate_worker", None)
        if worker is None:
            worker = getattr(manager, "llm_generate_worker", None)
    model_manager = getattr(worker, "_model_manager", None)
    return model_manager


def _active_runtime_metadata(req: Request):
    """Return metadata only when the initialized manager has a loaded model."""
    manager = _active_model_manager(req)
    return metadata_from_loaded_manager(manager) if manager is not None else None


def _configured_artifact_metadata():
    """Return facts for a configured artifact already present on disk."""
    try:
        settings = LLMGeneratorSettings.objects.first()
    except Exception as exc:
        logger.debug("Could not get configured model path: %s", exc)
        return None
    configured_path = getattr(settings, "model_path", None)
    if not isinstance(configured_path, str) or not configured_path.strip():
        return None
    path = Path(configured_path).expanduser()
    if not path.is_file():
        return None
    model_id = str(getattr(settings, "model_id", "") or "")
    if not model_id:
        model_id = LLMProviderConfig.resolve_model_id("local", path.name)
    metadata = build_ollama_runtime_metadata(path, model_id=model_id)
    return metadata if metadata.name else None


# ---------------------------------------------------------------------------
# Read-only metadata endpoints
# ---------------------------------------------------------------------------


@router.get("/api/tags")
def ollama_tags(req: Request) -> dict[str, Any]:
    """Handle the Ollama /api/tags endpoint."""
    metadata = _active_runtime_metadata(req) or _configured_artifact_metadata()
    return {
        "models": [metadata.list_model()] if metadata is not None else []
    }


@router.get("/api/version")
def ollama_version() -> dict[str, str]:
    """Handle the Ollama /api/version endpoint."""
    return {"version": "0.9.0"}


@router.get("/api/ps")
def ollama_ps(req: Request) -> dict[str, Any]:
    """Handle the Ollama /api/ps endpoint."""
    app = getattr(req.app.state, "airunner_app", None)
    if app is None or not is_llm_model_loaded(
        app,
        lifecycle=_lifecycle_service(req),
    ):
        return {"models": []}
    metadata = _active_runtime_metadata(req)
    return {"models": [metadata.process_model()] if metadata is not None else []}


@router.post("/api/show")
def ollama_show(body: dict) -> dict[str, Any]:
    """Handle the Ollama /api/show endpoint."""
    model_name = body.get("model") or body.get("name")
    if not isinstance(model_name, str) or not model_name.strip():
        raise HTTPException(status_code=400, detail="model_required")

    model = resolve_ollama_model(model_name)
    if model is not None:
        return ollama_show_metadata(model)

    configured_name = configured_model_basename()
    requested_base = model_name.strip()
    if requested_base.casefold().endswith(":latest"):
        requested_base = requested_base[: -len(":latest")]
    if configured_name and requested_base.casefold() == configured_name.casefold():
        return ollama_show_unknown_metadata()
    raise HTTPException(status_code=404, detail="model_not_found")


# ---------------------------------------------------------------------------
# Streaming plumbing
# ---------------------------------------------------------------------------


def _ndjson_line(payload: dict[str, Any]) -> bytes:
    """Return one NDJSON line for the given payload dict."""
    return json.dumps(payload).encode("utf-8") + b"\n"


def _collect_text(
    app,
    prompt: str,
    llm_request: LLMRequest,
    request_id: str,
    callback: Callable[[dict[str, Any]], None],
) -> None:
    """Dispatch one chat request through the shared app LLM interface."""
    app.llm.send_request(
        prompt=prompt,
        action=LLMActionType.CHAT,
        llm_request=llm_request,
        request_id=request_id,
        callback=callback,
        # Ollama's API has no concept of TTS. Leaving this at its
        # do_tts_reply=True default silently selects the
        # "combined_tts" GGUF runtime profile for a plain text
        # completion request, which uses different generation/stop
        # handling than the "default" profile.
        do_tts_reply=False,
    )


def _chat_prompt_parts(
    messages: list[dict[str, Any]],
) -> tuple[str, str]:
    """Return the system prompt and a rendered multi-turn prompt.

    `send_request` (see llm_request_dispatch_mixin.py) takes exactly one
    `prompt` string per call and, in raw_mode, does NOT reload prior
    turns from server-side conversation state — Ollama's wire protocol
    is stateless-client-resends-everything, so there is no caller
    session id to key that state on anyway. Earlier this function kept
    only the system message and the LAST role:"user" message, silently
    dropping every assistant tool_calls / tool-result turn the caller
    sent — a multi-turn tool-calling loop (every real agentic harness)
    would see the daemon "forget" it had already run a tool and repeat
    the same action every turn. Fixed by rendering every non-system
    message into one transcript, oldest-first, so the model can see
    what it has already done.
    """
    system_prompt = ""
    rendered_turns: List[str] = []
    last_role = "user"
    for message in messages:
        role = message.get("role", "user")
        if role == "system":
            system_prompt = message.get("content", "")
            continue
        rendered = _render_prompt_turn(message)
        if rendered:
            rendered_turns.append(rendered)
            last_role = role
    # A prompt that ends immediately after a raw tool result (e.g. a large
    # file dump from read_file) trails off with no call-to-action — verified
    # live 2026-08-20 against Qwen3-14B and gpt-oss-20b: a large tool result
    # as the final turn reliably produced either a near-empty generation or a
    # generic off-task reply (e.g. ask_followup_question with a question
    # unrelated to the actual task), instead of continuing the task. Only
    # added when the prompt actually ends on a tool result — every other
    # ending (a fresh user turn, an assistant turn) already reads as "your
    # turn now" without needing this.
    if last_role == "tool":
        rendered_turns.append(
            "[Continue the task above using the tool result(s) just "
            "shown. Decide your next concrete action now — call a tool, "
            "or call attempt_completion if the task is genuinely done.]"
        )
    return system_prompt, "\n\n".join(rendered_turns)


def _render_prompt_turn(message: dict[str, Any]) -> str:
    """Render one non-system chat message into one transcript entry."""
    role = message.get("role", "user")
    content = (message.get("content") or "").strip()
    if role == "assistant":
        calls = message.get("tool_calls") or []
        call_lines = [_render_tool_call(call) for call in calls]
        parts = ([content] if content else []) + call_lines
        return "\n".join(parts)
    if role == "tool":
        name = message.get("name") or "tool"
        return f'[Result of "{name}"]: {content}'
    return content


def _render_tool_call(call: dict[str, Any]) -> str:
    """Render one prior assistant tool call for the prompt transcript."""
    function = call.get("function", {}) if isinstance(call, dict) else {}
    name = function.get("name", "?")
    arguments = function.get("arguments", {})
    return f'[Called tool "{name}" with arguments {arguments}]'


def _ollama_chat_request(
    options: dict[str, Any],
    system_prompt: str,
    tools: list[dict[str, Any]],
    think: Any = None,
    tool_choice: Any = None,
) -> LLMRequest:
    """Build the LLMRequest used by Ollama chat endpoints."""
    from .legacy_sampling_bounds import (
        clamp_max_tokens,
        clamp_repetition_penalty,
        clamp_temperature,
    )

    if not isinstance(options, dict):
        raise HTTPException(status_code=400, detail="invalid_options")
    if not isinstance(tools, list):
        raise HTTPException(status_code=400, detail="invalid_tools")
    if think is not None and not isinstance(think, bool):
        raise HTTPException(status_code=400, detail="invalid_think")
    if tool_choice is not None and not isinstance(tool_choice, (str, dict)):
        raise HTTPException(status_code=400, detail="invalid_tool_choice")
    llm_request = LLMRequest()
    llm_request.temperature = clamp_temperature(options.get("temperature"))
    llm_request.max_new_tokens = clamp_max_tokens(options.get("num_predict"))
    # Per-request sampling override (headlesscode's identical-consecutive-
    # call guardrail sends this once it detects a repeat streak, as an
    # alternative to a text-only nudge — see loop.ts's
    # DEFAULT_IDENTICAL_CALL_REPEAT_PENALTY_BOOST). Falls through to the
    # LLMRequest dataclass default (1.15) when the caller doesn't send it,
    # matching prior behavior exactly.
    if "repeat_penalty" in options:
        llm_request.repetition_penalty = clamp_repetition_penalty(
            options["repeat_penalty"]
        )
    # Serve the model the way a real Ollama server does: only the
    # caller's own messages, no default companion-chatbot persona, no
    # mood/datetime/style/memory injection, and no tool categories
    # forced in behind the caller's back.
    llm_request.raw_mode = True
    if system_prompt:
        llm_request.system_prompt = system_prompt
    llm_request.use_memory = False
    if isinstance(think, bool):
        llm_request.enable_thinking = think
    if tools:
        # Bind the caller's own tool schemas natively for one turn;
        # any resulting tool_calls are returned unexecuted for the
        # caller to run themselves (see WorkflowManager.bind_client_tools).
        # tool_categories is left at its dataclass default (empty
        # list = no internal tools) since request_handling_mixin's
        # client_tools branch takes over from here.
        llm_request.client_tools = tools
        llm_request.client_tool_choice = tool_choice
    else:
        llm_request.tool_categories = []
    return llm_request


# ---------------------------------------------------------------------------
# /api/chat
# ---------------------------------------------------------------------------


@router.post("/api/chat", response_model=None)
def ollama_chat(body: dict, req: Request) -> StreamingResponse | dict[str, Any]:
    """Handle the Ollama /api/chat endpoint."""
    app = ensure_llm_model_loaded(req)
    messages = body.get("messages", [])
    if not messages:
        raise HTTPException(status_code=400, detail="messages is required")
    tools = body.get("tools", [])
    model = body.get("model", "airunner:latest")
    stream = body.get("stream", True)
    options = body.get("options", {})
    system_prompt, prompt = _chat_prompt_parts(messages)
    llm_request = _ollama_chat_request(
        options,
        system_prompt,
        tools,
        body.get("think"),
        body.get("tool_choice"),
    )
    request_id = str(uuid.uuid4())

    if not stream:
        return _ollama_chat_non_stream(app, prompt, model, llm_request, request_id)
    return StreamingResponse(
        _ollama_chat_stream(app, prompt, model, llm_request, request_id),
        media_type="application/x-ndjson",
    )


def _ollama_chat_stream(app, prompt: str, model: str, llm_request: LLMRequest, request_id: str):
    """Yield one streaming Ollama chat response."""
    start_time = time.monotonic()
    accumulated_response: List[str] = []
    error_frame = lambda reason: _ollama_chat_stream_error_frame(model, reason)

    observer = LegacyCompletionObserver(
        request_id,
        error_frame,
        cancel=lambda: cancel_owned_llm_request(app, request_id),
    )
    callback = _make_ollama_chat_stream_callback(
        observer, error_frame, accumulated_response, start_time, model
    )

    observer.start_dispatch(
        lambda cb: _collect_text(app, prompt, llm_request, request_id, cb),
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


def _ollama_chat_non_stream(app, prompt: str, model: str, llm_request: LLMRequest, request_id: str):
    """Return one non-streaming Ollama chat response."""
    start_time = time.monotonic()
    final_usage: list[dict[str, Any] | None] = [None]
    observer = LegacyCompletionObserver(
        request_id,
        lambda reason: _ndjson_line(
            _ollama_chat_error(
                model,
                {"role": "assistant", "content": ""},
                "Request timeout" if reason == "timeout" else "LLM generation failed",
            )
        ),
        cancel=lambda: cancel_owned_llm_request(app, request_id),
    )
    callback = _make_ollama_chat_callback(observer, final_usage)

    observer.start_dispatch(
        lambda cb: _collect_text(app, prompt, llm_request, request_id, cb),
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

    return _assemble_ollama_completion(model, events, start_time, final_usage)


def _ollama_chat_stream_error_frame(model: str, reason: str) -> bytes:
    """Return one NDJSON chat error payload for a stream failure."""
    error = "Request timeout" if reason == "timeout" else (
        "Response exceeded the configured output limit"
        if reason == "overflow"
        else "LLM generation failed"
    )
    return _ndjson_line(
        _ollama_chat_error(model, {"role": "assistant", "content": ""}, error)
    )


def _make_ollama_chat_stream_callback(
    observer, error_frame, accumulated_response, start_time, model
):
    """Build the callback that publishes one streaming chat update."""

    def callback(data: dict[str, Any]) -> None:
        """Publish one streaming Ollama chat update."""
        response = data.get("response")
        if not response:
            return
        if failed_runtime_response(response):
            _publish_stream_backend_error(observer, error_frame)
            return
        if _skips_stream_response(response):
            return
        is_final = response.is_end_of_message
        content = _stream_delta_content(
            response, is_final, accumulated_response
        )
        observer.publish(
            payload=_ndjson_line(
                _build_stream_chunk_payload(
                    model, response, content, is_final, start_time
                )
            ),
            text=content,
            terminal=is_final,
        )

    return callback


def _publish_stream_backend_error(observer, error_frame) -> None:
    """Publish the terminal backend-error event for one stream."""
    observer.publish(
        payload=error_frame("backend_error"),
        terminal=True,
        failed=True,
        failure_reason="backend_error",
    )


def _skips_stream_response(response) -> bool:
    """Return whether one response event carries no visible reply."""
    if getattr(response, "is_system_message", False):
        return True
    # "thinking"-type events carry the model's chain-of-thought, not
    # the visible reply — including them (and, worse, treating a
    # thinking-phase is_end_of_message as the whole response being
    # done) truncates the reply right at the thinking/answer
    # boundary, before the actual answer has even been generated.
    return getattr(response, "message_type", None) == "thinking"


def _stream_delta_content(response, is_final: bool, accumulated_response) -> str:
    """Return the incremental delta for one streaming chunk."""
    if not is_final:
        content = response.message
        if content:
            accumulated_response.append(content)
        return content
    # Ollama's streaming protocol treats every chunk's
    # "content" as an incremental delta — the terminal
    # done:true line carries an EMPTY content field, since
    # everything was already delivered by prior chunks.
    # Consumers that concatenate deltas (e.g. LangChain's
    # ChatOllama) duplicate the whole answer if this line
    # repeats it. final_visible_message is only used as a
    # fallback when nothing was actually streamed.
    return (
        "" if accumulated_response
        else (getattr(response, "final_visible_message", None) or "")
    )


def _build_stream_chunk_payload(model, response, content, is_final, start_time):
    """Build one Ollama streaming chunk payload."""
    message: dict[str, Any] = {
        "role": "assistant",
        "content": content,
    }
    if getattr(response, "tool_calls", None):
        message["tool_calls"] = response.tool_calls
        message["content"] = ""
    payload = {
        "model": model,
        "created_at": _created_at(),
        "message": message,
        "done": is_final,
    }
    if is_final:
        payload.update(
            _ollama_chat_timings(start_time, response_usage(response))
        )
        payload["done_reason"] = "stop"
    return payload


def _make_ollama_chat_callback(observer, final_usage):
    """Build the callback that publishes one non-streaming chat update."""

    def callback(data: dict[str, Any]) -> None:
        """Publish one non-streaming Ollama chat update."""
        response = data.get("response")
        if not response:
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
        if getattr(response, "is_end_of_message", False):
            final_usage[0] = response_usage(response)
        tools = getattr(response, "tool_calls", None) or []
        final_visible = getattr(response, "final_visible_message", None)
        observer.publish(
            text=final_visible if final_visible else (response.message or ""),
            tools=tuple(tools),
            terminal=bool(response.is_end_of_message),
            replace_text=bool(final_visible),
        )

    return callback


def _assemble_ollama_completion(model, events, start_time, final_usage):
    """Assemble collected events into the non-streaming completion body."""
    complete_message: List[str] = []
    tool_calls_result: List[Any] = []
    for event in events:
        if event.replace_text:
            complete_message.clear()
        if event.text:
            complete_message.append(event.text)
        tool_calls_result.extend(event.tools)

    full_response = "".join(complete_message)
    message: dict[str, Any] = {"role": "assistant", "content": full_response}
    if tool_calls_result:
        message["tool_calls"] = tool_calls_result
        message["content"] = ""
    return {
        "model": model,
        "created_at": _created_at(),
        "message": message,
        "done_reason": "stop",
        "done": True,
        **_ollama_chat_timings(start_time, final_usage[0]),
    }


def _ollama_chat_error(
    model: str, message: dict[str, Any], error: str
) -> dict[str, Any]:
    """Return one terminal Ollama chat error payload."""
    return {
        "model": model,
        "created_at": _created_at(),
        "message": message,
        "done": True,
        "error": error,
    }


def _ollama_chat_timings(
    start_time: float,
    usage: dict[str, Any] | None = None,
) -> dict[str, int]:
    """Return elapsed time and any provider-reported chat usage."""
    return _ollama_timings(start_time, usage)


# ---------------------------------------------------------------------------
# /api/generate
# ---------------------------------------------------------------------------


def _ollama_generate_request(data: dict[str, Any]) -> LLMRequest:
    """Build the LLMRequest used by Ollama generate endpoints."""
    from .legacy_sampling_bounds import clamp_max_tokens, clamp_temperature

    llm_request = LLMRequest()
    options = data.get("options", {})
    if not isinstance(options, dict):
        raise HTTPException(status_code=400, detail="invalid_options")
    llm_request.temperature = clamp_temperature(options.get("temperature"))
    llm_request.max_new_tokens = clamp_max_tokens(options.get("num_predict"))
    system = data.get("system", "")
    if system:
        llm_request.system_prompt = system
    return llm_request


@router.post("/api/generate", response_model=None)
def ollama_generate(body: dict, req: Request) -> StreamingResponse | dict[str, Any]:
    """Handle the Ollama /api/generate endpoint."""
    app = ensure_llm_model_loaded(req)
    prompt = body.get("prompt", "")
    if not prompt:
        raise HTTPException(status_code=400, detail="prompt is required")
    llm_request = _ollama_generate_request(body)
    request_id = str(uuid.uuid4())
    model = body.get("model", "airunner:latest")

    if body.get("stream", True):
        return StreamingResponse(
            _ollama_generate_stream(app, prompt, model, llm_request, request_id),
            media_type="application/x-ndjson",
        )
    return _ollama_generate_non_stream(
        app, prompt, model, llm_request, request_id
    )


def _ollama_generate_stream_callback(observer: LegacyCompletionObserver, error_frame, model: str, start_time: float) -> Callable[[dict[str, Any]], None]:
    """Return one streaming Ollama generate update callback."""

    def callback(data: dict[str, Any]) -> None:
        """Publish one streaming Ollama generate update."""
        response = data.get("response")
        if not response:
            return
        if failed_runtime_response(response):
            observer.publish(
                payload=error_frame("backend_error"),
                terminal=True,
                failed=True,
                failure_reason="backend_error",
            )
            return
        if getattr(response, "is_system_message", False):
            return
        payload = {
            "model": model,
            "created_at": _created_at(),
            "response": response.message,
            "done": response.is_end_of_message,
        }
        if response.is_end_of_message:
            payload.update(_ollama_timings(start_time, response_usage(response)))
        observer.publish(
            payload=_ndjson_line(payload),
            text=getattr(response, "message", "") or "",
            terminal=bool(response.is_end_of_message),
        )

    return callback


def _ollama_generate_stream(app, prompt: str, model: str, llm_request: LLMRequest, request_id: str):
    """Yield one streaming Ollama generate response."""
    start_time = time.monotonic()

    def error_frame(reason: str) -> bytes:
        """Return one NDJSON generate error payload for a stream failure."""
        error = "Request timeout" if reason == "timeout" else (
            "Response exceeded the configured output limit"
            if reason == "overflow"
            else "LLM generation failed"
        )
        return _ndjson_line(_ollama_generate_error(model, error))

    observer = LegacyCompletionObserver(
        request_id,
        error_frame,
        cancel=lambda: cancel_owned_llm_request(app, request_id),
    )

    callback = _ollama_generate_stream_callback(observer, error_frame, model, start_time)

    observer.start_dispatch(
        lambda cb: _collect_text(app, prompt, llm_request, request_id, cb),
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


def _ollama_generate_non_stream_callback(observer: LegacyCompletionObserver, final_usage: list) -> Callable[[dict[str, Any]], None]:
    """Return one non-streaming Ollama generate update callback."""

    def callback(data: dict[str, Any]) -> None:
        """Publish one non-streaming Ollama generate update."""
        response = data.get("response")
        if not response:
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
        if getattr(response, "is_end_of_message", False):
            final_usage[0] = response_usage(response)
        observer.publish(
            text=getattr(response, "message", "") or "",
            terminal=bool(response.is_end_of_message),
        )

    return callback


def _ollama_generate_non_stream_result(model: str, start_time: float, events: list, final_usage: list) -> dict[str, Any]:
    """Return one non-streaming generate payload or raise on failure."""
    if events[-1].failed:
        if events[-1].failure_reason == "timeout":
            raise HTTPException(status_code=504, detail="Request timeout")
        raise HTTPException(status_code=500, detail="LLM generation failed")

    full_response = "".join(event.text for event in events)
    return {
        "model": model,
        "created_at": _created_at(),
        "response": full_response,
        "done": True,
        **_ollama_timings(start_time, final_usage[0]),
    }


def _ollama_generate_non_stream(app, prompt: str, model: str, llm_request: LLMRequest, request_id: str):
    """Return one non-streaming Ollama generate response."""
    start_time = time.monotonic()
    final_usage: list[dict[str, Any] | None] = [None]
    observer = LegacyCompletionObserver(
        request_id,
        lambda reason: _ndjson_line(
            _ollama_generate_error(
                model,
                "Request timeout" if reason == "timeout" else "LLM generation failed",
            )
        ),
        cancel=lambda: cancel_owned_llm_request(app, request_id),
    )
    callback = _ollama_generate_non_stream_callback(observer, final_usage)
    observer.start_dispatch(
        lambda cb: _collect_text(app, prompt, llm_request, request_id, cb),
        callback,
    )
    try:
        events = observer.collect()
    finally:
        observer.close()
    return _ollama_generate_non_stream_result(model, start_time, events, final_usage)


def _ollama_generate_error(model: str, message: str) -> dict[str, Any]:
    """Return one terminal Ollama generate error payload."""
    return {
        "model": model,
        "created_at": _created_at(),
        "response": "",
        "done": True,
        "error": message,
    }


# ---------------------------------------------------------------------------
# /api/embed, /api/embeddings, /api/pull, /api/copy, /api/create
# ---------------------------------------------------------------------------


@router.post("/api/embed")
async def ollama_embed(body: dict[str, Any], req: Request) -> dict[str, Any]:
    """Return `{model, embeddings}` for one or many `input` texts."""
    return await handle_ollama_embedding_async(body, req, legacy=False)


@router.post("/api/embeddings")
async def ollama_embeddings(body: dict[str, Any], req: Request) -> dict[str, Any]:
    """Return `{embedding}` for the legacy single `prompt` contract."""
    return await handle_ollama_embedding_async(body, req, legacy=True)


@router.post("/api/pull", response_model=None)
async def ollama_pull(body: dict[str, Any], req: Request) -> StreamingResponse | dict[str, str]:
    """Pull one supported catalog model through the shared download service."""
    model_name = body.get("model") or body.get("name")
    if not isinstance(model_name, str) or not model_name.strip():
        raise HTTPException(status_code=400, detail="model_required")
    stream = body.get("stream", False)
    if not isinstance(stream, bool):
        raise HTTPException(status_code=400, detail="invalid_stream_value")

    model = resolve_ollama_model(model_name)
    if model is None:
        raise HTTPException(status_code=404, detail="model_not_found")

    from .downloads import get_download_job_service

    service = get_download_job_service(req)
    try:
        job_id = await service.start_huggingface_download(
            repo_id=model.repo_id,
            model_type=model.download_type,
            gguf_filename=model.gguf_filename,
            prefer_pre_quantized=True,
        )
    except ProviderDownloadDisabled as exc:
        raise HTTPException(
            status_code=403,
            detail="provider_download_disabled",
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail="invalid_model_download_request",
        ) from exc
    except Exception as exc:
        logger.exception("Could not start Ollama model pull")
        raise HTTPException(
            status_code=502,
            detail="model_pull_unavailable",
        ) from exc

    if stream:
        return StreamingResponse(
            stream_ollama_pull(service, job_id, req),
            media_type="application/x-ndjson",
        )
    return await wait_for_ollama_pull(service, job_id, req)


@router.post("/api/copy")
def ollama_copy(_body: dict) -> dict[str, str]:
    """Reject model copies: the daemon serves one local model only."""
    raise HTTPException(status_code=501, detail="Not implemented")


@router.post("/api/create")
def ollama_create(body: dict):
    """Reject model creation: the daemon serves one local model only."""
    raise HTTPException(status_code=501, detail="Not implemented")
