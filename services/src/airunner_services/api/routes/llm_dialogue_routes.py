"""Single-turn dialogue routes for ChatModelFactory delegation."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from airunner_services.runtimes.contracts import (
    ChatMessage as RuntimeChatMessage,
)
from airunner_services.runtimes.contracts import MessageRole

from .llm_contracts import DialogueRequest, DialogueResponse
from .llm_runtime import (
    invoke_llm_runtime,
    require_runtime_registry,
    resolve_llm_client,
    to_runtime_messages,
)

router = APIRouter()


@router.post(
    "/dialogue",
    response_model=DialogueResponse,
    response_model_exclude_none=True,
)
async def dialogue_turn(
    request: DialogueRequest, req: Request
) -> DialogueResponse:
    """Run one single-turn dialogue generation.

    Additive surface under contract v1: text in, text plus usage out.
    The framework ChatModelFactory can delegate DIALOGUE here when
    ``UWUCHAT_ENGINE_BASE_URL`` is configured.
    """
    messages = request.messages or []
    if not messages:
        prompt = (request.prompt or "").strip()
        if not prompt:
            raise HTTPException(
                status_code=400, detail="prompt or messages required"
            )
        messages = [RuntimeChatMessage(
            role=MessageRole.USER, content=prompt
        )]
    else:
        messages = to_runtime_messages(messages)
    client = resolve_llm_client(require_runtime_registry(req))
    content, finish_reason, _tools, usage = await invoke_llm_runtime(
        client,
        messages,
        request.model,
        request.gguf_runtime_profile,
        request.temperature,
        request.max_tokens,
        request.enable_thinking,
    )
    return DialogueResponse(
        text=content,
        finish_reason=finish_reason,
        usage=usage or {},
        model=request.model or "default",
    )


__all__ = ["router"]
