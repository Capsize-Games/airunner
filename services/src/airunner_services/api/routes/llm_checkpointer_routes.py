"""Checkpointer persistence routes (thread-keyed HTTP store)."""

from __future__ import annotations

import copy
import threading
import uuid
from collections import OrderedDict
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query

from .llm_checkpointer_serde import SerdeError, deserialize_messages
from .llm_checkpointer_serde import serialize_messages
from .llm_contracts import (
    CheckpointClearResponse,
    CheckpointListItem,
    CheckpointListRequest,
    CheckpointListResponse,
    CheckpointLoadResponse,
    CheckpointSaveRequest,
    CheckpointSaveResponse,
    CheckpointVersionItem,
    CheckpointVersionsRequest,
    CheckpointVersionsResponse,
    MessageDeserializeRequest,
    MessageDeserializeResponse,
    MessageSerializeRequest,
    MessageSerializeResponse,
)

router = APIRouter()

_STORE: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
_LOCK = threading.Lock()
_MAX_THREADS = 100
_MAX_VERSIONS = 100


def _clear_store() -> None:
    """Drop every stored checkpoint (test isolation)."""
    with _LOCK:
        _STORE.clear()


def _resolve_checkpoint_id(checkpoint: dict[str, Any]) -> str:
    provided = checkpoint.get("id")
    if isinstance(provided, str) and provided.strip():
        return provided
    return str(uuid.uuid4())


def _append_version(thread: str, record: dict[str, Any]) -> None:
    versions = _STORE.setdefault(thread, [])
    versions.append(record)
    del versions[:-_MAX_VERSIONS]
    _STORE.move_to_end(thread)
    while len(_STORE) > _MAX_THREADS:
        _STORE.popitem(last=False)


def _latest(thread: str) -> Optional[dict[str, Any]]:
    versions = _STORE.get(thread)
    return versions[-1] if versions else None


def _find_version(
    thread: str, checkpoint_id: str
) -> Optional[dict[str, Any]]:
    for record in reversed(_STORE.get(thread) or []):
        if record.get("checkpoint_id") == checkpoint_id:
            return record
    return None


def _list_items(
    thread_id: Optional[str], prefix: Optional[str], limit: int
) -> list[CheckpointListItem]:
    want_id = (thread_id or "").strip() or None
    want_prefix = (prefix or "").strip() or None
    items: list[CheckpointListItem] = []
    for thread in sorted(_STORE):
        if want_id is not None and thread != want_id:
            continue
        if want_prefix is not None and not thread.startswith(want_prefix):
            continue
        latest = _latest(thread)
        if latest is None:
            continue
        items.append(
            CheckpointListItem(
                thread_id=thread,
                checkpoint_id=str(latest.get("checkpoint_id", "")),
                checkpoint=copy.deepcopy(latest.get("checkpoint") or {}),
                metadata=copy.deepcopy(latest.get("metadata")),
                version_count=len(_STORE.get(thread) or []),
            )
        )
        if len(items) >= limit:
            break
    return items


@router.post(
    "/checkpoint/save",
    response_model=CheckpointSaveResponse,
    response_model_exclude_none=True,
)
async def save_checkpoint(
    body: CheckpointSaveRequest,
) -> CheckpointSaveResponse:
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
        _append_version(thread_id, record)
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
    key = (thread_id or "").strip()
    if not key:
        raise HTTPException(status_code=400, detail="thread_id required")
    wanted = (checkpoint_id or "").strip() or None
    with _LOCK:
        snapshot = None
        if wanted is not None:
            snapshot = copy.deepcopy(_find_version(key, wanted))
        else:
            snapshot = copy.deepcopy(_latest(key))
    if snapshot is None:
        return CheckpointLoadResponse(thread_id=key, exists=False)
    return CheckpointLoadResponse(
        thread_id=key,
        exists=True,
        checkpoint=snapshot.get("checkpoint"),
        metadata=snapshot.get("metadata"),
        checkpoint_id=snapshot.get("checkpoint_id"),
    )


@router.post(
    "/checkpoint/list",
    response_model=CheckpointListResponse,
    response_model_exclude_none=True,
)
async def list_checkpoints(
    body: CheckpointListRequest,
) -> CheckpointListResponse:
    limit = max(1, min(100, int(body.limit or 50)))
    with _LOCK:
        items = _list_items(body.thread_id, body.thread_prefix, limit)
    return CheckpointListResponse(
        checkpoints=items, total=len(items)
    )


@router.post(
    "/checkpoint/versions",
    response_model=CheckpointVersionsResponse,
    response_model_exclude_none=True,
)
async def checkpoint_versions(
    body: CheckpointVersionsRequest,
) -> CheckpointVersionsResponse:
    key = (body.thread_id or "").strip()
    if not key:
        raise HTTPException(status_code=400, detail="thread_id required")
    limit = max(1, min(100, int(body.limit or 50)))
    with _LOCK:
        history = copy.deepcopy(_STORE.get(key) or [])
    versions = [
        CheckpointVersionItem(
            checkpoint_id=str(record.get("checkpoint_id", "")),
            checkpoint=record.get("checkpoint") or {},
            metadata=record.get("metadata"),
        )
        for record in history[-limit:]
    ]
    return CheckpointVersionsResponse(
        thread_id=key,
        exists=bool(history),
        versions=versions,
        count=len(history),
    )


@router.post(
    "/checkpoint/messages/serialize",
    response_model=MessageSerializeResponse,
    response_model_exclude_none=True,
)
async def serialize_messages_route(
    body: MessageSerializeRequest,
) -> MessageSerializeResponse:
    try:
        messages = serialize_messages(list(body.messages))
    except SerdeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return MessageSerializeResponse(messages=messages)


@router.post(
    "/checkpoint/messages/deserialize",
    response_model=MessageDeserializeResponse,
    response_model_exclude_none=True,
)
async def deserialize_messages_route(
    body: MessageDeserializeRequest,
) -> MessageDeserializeResponse:
    try:
        messages = deserialize_messages(list(body.messages))
    except SerdeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return MessageDeserializeResponse(messages=messages)


@router.delete(
    "/checkpoint/{thread_id}",
    response_model=CheckpointClearResponse,
    response_model_exclude_none=True,
)
async def clear_checkpoint(thread_id: str) -> CheckpointClearResponse:
    key = (thread_id or "").strip()
    if not key:
        raise HTTPException(status_code=400, detail="thread_id required")
    with _LOCK:
        deleted = _STORE.pop(key, None) is not None
    return CheckpointClearResponse(thread_id=key, deleted=deleted)


__all__ = ["router"]
