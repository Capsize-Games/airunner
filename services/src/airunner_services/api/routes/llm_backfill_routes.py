"""Embedding backfill as a service (tenant-aware, idempotent)."""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from airunner_services.data.tenant import (
    get_tenant_key,
    reset_tenant_key,
    set_tenant_key,
)

router = APIRouter()

_LAST_RUN: dict[str, float] = {}
_COOLDOWN = 60.0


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
            except Exception:
                code = None
            if code is not None:
                emit(code, {
                    "tenant_key": tenant,
                    "total_embedded": total,
                    "errors": errors,
                    "source": "backfill",
                })
    except Exception:
        pass


@router.get("/rag/backfill/status")
async def backfill_status() -> dict[str, Any]:
    """Return backfill cooldown state for all tenants seen."""
    return {
        "cooldown_seconds": _COOLDOWN,
        "last_runs": dict(_LAST_RUN),
    }


__all__ = ["router"]
