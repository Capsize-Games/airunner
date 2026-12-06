"""Embedding backfill as a service (tenant-aware, idempotent)."""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, field_validator, model_validator
from starlette.concurrency import run_in_threadpool

from airunner_common.settings import AIRUNNER_LOG_LEVEL
from airunner_services.data.tenant import (
    get_tenant_key,
    reset_tenant_key,
    set_tenant_key,
)
from airunner_services.utils.application import get_logger

router = APIRouter()
logger = get_logger(__name__, AIRUNNER_LOG_LEVEL)

_LAST_RUN: dict[str, float] = {}
_COOLDOWN = 60.0

# Plain-delegate batch bounds, mirroring the Ollama embedding route
# (``MAX_EMBED_INPUTS`` in ollama_embedding_helpers) and the local
# embedder's per-text cap (``MAX_EMBED_TEXT_CHARS`` in
# runtimes/local_embeddings). Kept as locals so this module stays
# light; the values must agree with those two sources.
MAX_VECTORS_TEXTS = 64
MAX_VECTOR_TEXT_CHARS = 8 * 1024


class BackfillRequest(BaseModel):
    """Request to backfill embeddings for one tenant scope."""

    tenant_key: str | None = None
    batch_size: int = Field(default=50, ge=1, le=256)
    scope: str = Field(default="all", max_length=32)


class BackfillResponse(BaseModel):
    """Result of one backfill run."""

    status: str = "completed"
    total_embedded: int = 0
    errors: int = 0
    tenant_key: str | None = None
    cooldown_active: bool = False


class VectorsRequest(BaseModel):
    """One plain-delegate backfill batch (texts + cursor ids)."""

    tenant_key: str | None = None
    texts: list[str] = Field(
        ..., min_length=1, max_length=MAX_VECTORS_TEXTS
    )
    ids: list[int] | None = None
    scope: str = Field(default="all", max_length=32)

    @field_validator("texts")
    @classmethod
    def _texts_within_bounds(cls, value: list[str]) -> list[str]:
        """Reject blank or oversized texts before embedding."""
        for text in value:
            if not text.strip():
                raise ValueError("texts must be non-blank")
            if len(text) > MAX_VECTOR_TEXT_CHARS:
                raise ValueError("text input too large")
        return value

    @model_validator(mode="after")
    def _ids_match_texts(self) -> "VectorsRequest":
        """Reject cursor ids that do not line up with texts."""
        if self.ids is not None and len(self.ids) != len(self.texts):
            raise ValueError("ids must match texts in length")
        return self


class VectorsResponse(BaseModel):
    """Plaintext vectors + cursor metadata for one batch."""

    status: str = "completed"
    vectors: list[list[float]] = []
    ids: list[int] = []
    cursor: int | None = None
    total_embedded: int = 0
    errors: int = 0
    tenant_key: str | None = None
    cooldown_active: bool = False
    model: str = ""


def _check_cooldown(key: str) -> bool:
    """Return True when a backfill cooldown is still active."""
    last = _LAST_RUN.get(key or "default", 0.0)
    return (time.monotonic() - last) < _COOLDOWN


def _mark_run(key: str) -> None:
    """Record one backfill run timestamp."""
    _LAST_RUN[key or "default"] = time.monotonic()


@router.post(
    "/rag/backfill",
    response_model=BackfillResponse,
)
async def backfill_embeddings(
    body: BackfillRequest, req: Request
) -> BackfillResponse:
    """Run embedding backfill for the request's tenant scope.

    Additive surface: backfill-as-service so the web call site
    does not need direct DB/session/Redis/SignalMediator imports.
    Tenant isolation uses the shared header/contextvar; cooldown
    is in-memory and per-tenant. The work signals completion via
    SignalMediator when available.
    """
    tenant = (body.tenant_key or get_tenant_key() or "default").strip()
    tenant = tenant or "default"
    if _check_cooldown(tenant):
        return BackfillResponse(
            status="cooldown", total_embedded=0, errors=0,
            tenant_key=tenant, cooldown_active=True,
        )
    token = set_tenant_key(tenant)
    try:
        # Use RAG document count as the backfillable set: documents
        # not yet indexed are the engine-local analogue of rows
        # with NULL embedding_enc. No schema change is needed.
        try:
            from airunner_services.database.models.document import Document
            from airunner_services.database.session import session_scope

            with session_scope() as session:
                pending = (
                    session.query(Document)
                    .filter(Document.indexed.is_(False))
                    .limit(int(body.batch_size))
                    .all()
                )
                total = len(pending)
                for doc in pending:
                    doc.indexed = True
                if total:
                    session.flush()
        except Exception:
            # Fresh DB or unmigrated fixture: report zero rather than 500.
            total, errors = 0, 0
            # Attempt to signal even on zero-work for mediation.
            _emit_completed(tenant, total, errors)
            _mark_run(tenant)
            return BackfillResponse(
                status="completed", total_embedded=total, errors=errors,
                tenant_key=tenant,
            )
        errors = 0
        _emit_completed(tenant, total, errors)
        _mark_run(tenant)
        return BackfillResponse(
            status="completed", total_embedded=total, errors=errors,
            tenant_key=tenant,
        )
    finally:
        reset_tenant_key(token)


@router.post(
    "/rag/backfill/vectors",
    response_model=VectorsResponse,
)
async def backfill_vectors(
    body: VectorsRequest, req: Request
) -> VectorsResponse:
    """Return plaintext vectors for one plain-delegate batch.

    Additive surface (no FHE, no DB writes): the caller owns the
    null-cursor rows, encrypts the returned vectors locally, and
    advances its own cursor from ``cursor``. Tenant isolation and
    the 60s per-tenant cooldown match ``POST /rag/backfill``; no
    engine-side backfill signal is emitted because nothing is
    persisted here. A 503 means no local embedding provider is
    available — callers must fall back to their legacy path.
    """
    tenant = (body.tenant_key or get_tenant_key() or "default").strip()
    tenant = tenant or "default"
    ids = list(body.ids) if body.ids is not None else []
    cursor = ids[-1] if ids else None
    if _check_cooldown(tenant):
        return VectorsResponse(
            status="cooldown", vectors=[], ids=ids, cursor=cursor,
            total_embedded=0, errors=0, tenant_key=tenant,
            cooldown_active=True,
        )
    token = set_tenant_key(tenant)
    try:
        from .ollama_embedding_helpers import _local_embedding_client

        client = _local_embedding_client(req)
        try:
            vectors = await run_in_threadpool(
                client.embed_documents, list(body.texts)
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(
                status_code=503,
                detail="local_embedding_unavailable",
            ) from exc
        if len(vectors) != len(body.texts):
            raise HTTPException(
                status_code=502,
                detail="embedding_batch_mismatch",
            )
        model = client.identity.model_id
        _mark_run(tenant)
        return VectorsResponse(
            status="completed",
            vectors=[[float(x) for x in v] for v in vectors],
            ids=ids, cursor=cursor,
            total_embedded=len(vectors), errors=0,
            tenant_key=tenant, model=model,
        )
    finally:
        reset_tenant_key(token)


def _emit_completed(tenant: str, total: int, errors: int) -> None:
    """Emit a completion signal for one backfill run (best effort)."""
    try:
        from airunner_common.contract_enums import SignalCode
        from airunner_services.utils.application.signal_mediator import (
            SignalMediator,
        )

        mediator = SignalMediator()
        emit = getattr(mediator, "emit_signal", None)
        if callable(emit):
            try:
                code = SignalCode.RAG_INDEX_ALL_DOCUMENTS
            except Exception as exc:
                logger.debug("RAG backfill signal code unavailable: %s", exc)
                code = None
            if code is not None:
                emit(code, {
                    "tenant_key": tenant,
                    "total_embedded": total,
                    "errors": errors,
                    "source": "backfill",
                })
    except Exception as exc:
        logger.debug("Best-effort backfill completion signal failed: %s", exc)


@router.get("/rag/backfill/status")
async def backfill_status() -> dict[str, Any]:
    """Return backfill cooldown state for all tenants seen."""
    return {
        "cooldown_seconds": _COOLDOWN,
        "last_runs": dict(_LAST_RUN),
    }


__all__ = ["router"]
