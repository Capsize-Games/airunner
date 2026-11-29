"""Per-turn bridge routes (accumulate + retrieve)."""

from __future__ import annotations

import re
import threading
import uuid
from typing import Any, Optional

from fastapi import APIRouter, HTTPException

from .llm_contracts import (
    TurnAccumulateRequest,
    TurnAccumulateResponse,
    TurnRetrieveRequest,
    TurnRetrieveResponse,
    TurnRetrievalItem,
)

router = APIRouter()

_STORE: dict[str, list[dict[str, Any]]] = {}
_LOCK = threading.Lock()
_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _clear_store() -> None:
    """Drop every accumulated turn (test isolation)."""
    with _LOCK:
        _STORE.clear()


def _resolve_key(
    thread_id: Optional[str], conversation_id: Optional[int]
) -> str:
    """Resolve one accumulation key from thread or conversation."""
    text = (thread_id or "").strip()
    if text:
        return text
    if conversation_id is not None:
        return f"conv:{conversation_id}"
    return "default"


def _tokens(text: str) -> set[str]:
    """Return lowercase alphanumeric tokens for one string."""
    return set(_TOKEN_RE.findall(text.lower()))


def _score(content: str, query_tokens: set[str], query: str) -> float:
    """Score one turn against the query tokens (0..~1.2)."""
    if not query_tokens:
        return 0.0
    overlap = _tokens(content) & query_tokens
    base = len(overlap) / max(len(query_tokens), 1)
    if query.strip().lower() in content.lower():
        base += 0.2
    return round(base, 4)


def _context(turns: list[dict[str, Any]]) -> str:
    """Join the most recent (<=10) turns as one context block."""
    recent = turns[-10:]
    return "\n".join(
        f"{turn['role']}: {turn['content']}" for turn in recent
    )


@router.post(
    "/turns/accumulate",
    response_model=TurnAccumulateResponse,
    response_model_exclude_none=True,
)
async def accumulate_turn(
    body: TurnAccumulateRequest,
) -> TurnAccumulateResponse:
    """Append one turn to the thread's context store.

    Additive surface so the web per-turn bridge need not
    import the fork turn store. Retrieval is read-only and
    deterministic over the appended turns. ``concern``,
    ``voice`` and ``events`` are bridge state carried on the
    turn and echoed back (excluded when not supplied).
    """
    role = (body.role or "").strip()
    content = (body.content or "").strip()
    if not role or not content:
        raise HTTPException(status_code=400, detail="role+content required")
    key = _resolve_key(body.thread_id, body.conversation_id)
    turn_id = str(uuid.uuid4())
    with _LOCK:
        turns = _STORE.setdefault(key, [])
        turns.append(
            {
                "turn_id": turn_id,
                "role": role,
                "content": content,
                "metadata": body.metadata,
                "concern": body.concern,
                "voice": body.voice,
                "events": body.events,
            }
        )
        total = len(turns)
        context = _context(turns)
    return TurnAccumulateResponse(
        turn_id=turn_id,
        thread_key=key,
        total_turns=total,
        accumulated_context=context,
        concern=body.concern,
        voice=body.voice,
        events=body.events,
    )


@router.post(
    "/turns/retrieve",
    response_model=TurnRetrieveResponse,
    response_model_exclude_none=True,
)
async def retrieve_turns(
    body: TurnRetrieveRequest,
) -> TurnRetrieveResponse:
    """Retrieve turns ranked by token overlap with the query.

    An unknown thread is an empty result (never 500/404).
    ``mode="semantic"`` uses the same deterministic token-overlap
    ranking (this service has no embedding model); ``min_score``
    drops turns scoring below it; ``include_bridge_state``
    attaches each turn's stored concern/voice/events.
    """
    query = (body.query or "").strip()
    if not query:
        raise HTTPException(status_code=400, detail="query required")
    key = _resolve_key(body.thread_id, body.conversation_id)
    query_tokens = _tokens(query)
    with _LOCK:
        turns = list(_STORE.get(key) or [])
    scored = [
        (
            _score(str(turn.get("content", "")), query_tokens, query),
            index,
            turn,
        )
        for index, turn in enumerate(turns)
    ]
    floor = float(body.min_score or 0.0)
    scored = [
        entry for entry in scored if entry[0] > 0 and entry[0] >= floor
    ]
    scored.sort(key=lambda entry: (entry[0], entry[1]), reverse=True)

    def _item(entry: tuple) -> TurnRetrievalItem:
        entry_score, _, turn = entry
        concern = turn.get("concern") if body.include_bridge_state else None
        voice = turn.get("voice") if body.include_bridge_state else None
        events = turn.get("events") if body.include_bridge_state else None
        return TurnRetrievalItem(
            turn_id=str(turn["turn_id"]),
            role=str(turn["role"]),
            content=str(turn["content"]),
            score=entry_score,
            concern=concern,
            voice=voice,
            events=events,
        )

    items = [_item(entry) for entry in scored[: int(body.limit)]]
    return TurnRetrieveResponse(
        results=items,
        total_turns=len(turns),
        thread_key=key,
        mode=str(body.mode or "lexical"),
    )


__all__ = ["router"]
