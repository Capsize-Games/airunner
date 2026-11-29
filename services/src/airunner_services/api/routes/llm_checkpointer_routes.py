"""Checkpointer persistence routes (thread-keyed HTTP store)."""

from __future__ import annotations

import copy
import threading
import uuid
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query

from .llm_contracts import (
    CheckpointClearResponse,
    CheckpointLoadResponse,
    CheckpointSaveRequest,
    CheckpointSaveResponse,
)

router = APIRouter()

_STORE: dict[str, dict[str, Any]] = {}
_LOCK = threading.Lock()


def _clear_store() -> None:
    """Drop every stored checkpoint (test isolation)."""
    with _LOCK:
        _STORE.clear()


def _resolve_checkpoint_id(checkpoint: dict[str, Any]) -> str:
    """Return the checkpoint id, keeping a caller-provided one."""
    provided = checkpoint.get("id")
    if isinstance(provided, str) and provided.strip():
        return provided
    return str(uuid.uuid4())


@router.post(
    "/checkpoint/save",
    response_model=CheckpointSaveResponse,
    response_model_exclude_none=True,
)
async def save_checkpoint(
    body: CheckpointSaveRequest,
) -> CheckpointSaveResponse:
    """Persist one checkpoint under its thread id.

    Additive surface: LangGraph checkpointer persistence over
    HTTP so the web can stop importing the fork saver. The
    store is in-memory and thread-keyed; a re-save replaces
    the prior entry.
    """
    thread_id = (body.thread_id or "").strip()
    if not thread_id:
        raise HTTPException(status_code=400, detail="thread_id required")
    checkpoint_id = _resolve_checkpoint_id(copy.deepcopy(body.checkpoint))
    record = {
        "checkpoint_id": checkpoint_id,
        "checkpoint": copy.deepcopy(body.checkpoint),
        "metadata": copy.deepcopy(body.metadata),
    }
    with _LOCK:
        _STORE[thread_id] = record
    return CheckpointSaveResponse(
        thread_id=thread_id,
        checkpoint_id=checkpoint_id,
        saved=True,
    )


@router.get(
    "/checkpoint/load",
    response_model=CheckpointLoadResponse,
    response_model_exclude_none=True,
)
async def load_checkpoint(
    thread_id: str = Query(..., min_length=1, max_length=256),
    checkpoint_id: Optional[str] = Query(default=None, max_length=256),
) -> CheckpointLoadResponse:
    """Load one checkpoint by thread id.

    Returns ``exists=False`` (never 500) when the thread or
    the requested checkpoint id is unknown.
    """
    key = (thread_id or "").strip()
    if not key:
        raise HTTPException(status_code=400, detail="thread_id required")
    wanted = (checkpoint_id or "").strip() or None
    with _LOCK:
        record = _STORE.get(key)
        snapshot = copy.deepcopy(record) if record else None
    if snapshot is None or (
        wanted is not None and snapshot.get("checkpoint_id") != wanted
    ):
        return CheckpointLoadResponse(thread_id=key, exists=False)
    return CheckpointLoadResponse(
        thread_id=key,
        exists=True,
        checkpoint=snapshot.get("checkpoint"),
        metadata=snapshot.get("metadata"),
        checkpoint_id=snapshot.get("checkpoint_id"),
    )


@router.delete(
    "/checkpoint/{thread_id}",
    response_model=CheckpointClearResponse,
    response_model_exclude_none=True,
)
async def clear_checkpoint(thread_id: str) -> CheckpointClearResponse:
    """Clear one thread's stored checkpoint, if any."""
    key = (thread_id or "").strip()
    if not key:
        raise HTTPException(status_code=400, detail="thread_id required")
    with _LOCK:
        deleted = _STORE.pop(key, None) is not None
    return CheckpointClearResponse(thread_id=key, deleted=deleted)


__all__ = ["router"]
