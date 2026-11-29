"""LangChain chat model that delegates to the engine dialogue hook.

POSTs to ``POST /api/v1/llm/dialogue`` on the configured engine
(contract v1). Single-turn, text-in/text-out: the rendered chat
history is forwarded as ``messages`` and the returned ``text``,
``finish_reason`` and ``usage`` surface on the generation.
"""

from __future__ import annotations

from typing import Any, Iterator

import httpx
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    SystemMessage,
)
from langchain_core.outputs import (
    ChatGeneration,
    ChatGenerationChunk,
    ChatResult,
)

DIALOGUE_PATH = "/api/v1/llm/dialogue"

_ROLE_BY_TYPE = (
    (SystemMessage, "system"),
    (HumanMessage, "user"),
    (AIMessage, "assistant"),
)


def _message_text(content: Any) -> str:
    """Return plain text from one message's content payload."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                if block.get("type") == "text" and block.get("text"):
                    parts.append(str(block["text"]))
            elif isinstance(block, str) and block:
                parts.append(block)
        return "".join(parts)
    return str(content or "")


def messages_payload(messages: list[BaseMessage]) -> list[dict]:
    """Return contract-v1 messages for a LangChain history."""
    payload = []
    for message in messages:
        role = next(
            (r for cls, r in _ROLE_BY_TYPE if isinstance(message, cls)),
            None,
        )
        if role is None:
            continue
        payload.append(
            {"role": role, "content": _message_text(message.content)}
        )
    return payload


class EngineDialogueModel(BaseChatModel):
    """Chat model delegating DIALOGUE turns to the engine HTTP hook."""

    model_name: str = ""
    engine_base_url: str = "http://localhost:8000"
    engine_api_key: str = ""
    temperature: float = 0.7
    max_tokens: int = 500
    timeout: float = 30.0

    @property
    def _llm_type(self) -> str:
        return "engine-dialogue"

    def _headers(self) -> dict[str, str]:
        if not self.engine_api_key:
            return {}
        return {"Authorization": f"Bearer {self.engine_api_key}"}

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        del stop, run_manager, kwargs
        payload: dict = {
            "messages": messages_payload(messages),
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }
        if self.model_name:
            payload["model"] = self.model_name
        try:
            response = httpx.post(
                self.engine_base_url.rstrip("/") + DIALOGUE_PATH,
                json=payload,
                headers=self._headers(),
                timeout=self.timeout,
            )
            response.raise_for_status()
            data = response.json()
        except Exception as exc:
            raise RuntimeError(
                f"Engine dialogue request failed ({type(exc).__name__})"
            ) from exc
        text = data.get("text") if isinstance(data, dict) else None
        if not isinstance(text, str):
            raise RuntimeError(
                "Engine dialogue response missing text"
            )
        return ChatResult(
            generations=[
                ChatGeneration(
                    message=AIMessage(content=text),
                    generation_info={
                        "finish_reason": data.get("finish_reason"),
                        "usage": data.get("usage") or {},
                        "model": data.get("model") or self.model_name,
                    },
                )
            ]
        )

    def _stream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> Iterator[ChatGenerationChunk]:
        result = self._generate(
            messages, stop=stop, run_manager=run_manager, **kwargs
        )
        generation = result.generations[0]
        yield ChatGenerationChunk(
            message=AIMessageChunk(content=generation.message.content),
            generation_info=generation.generation_info,
        )
