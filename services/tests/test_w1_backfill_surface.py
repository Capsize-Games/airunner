"""Contract tests for the backfill/mediation surface (W1-4)."""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from airunner_services.api import server as server_module
from airunner_services.api.routes.llm_backfill_routes import (
    BackfillRequest,
    router,
)
from airunner_services.api.server import create_app


def _client(monkeypatch):
    monkeypatch.setenv("AIRUNNER_API_KEY", "")
    monkeypatch.setenv("AIRUNNER_INSECURE_NO_AUTH", "1")
    app = create_app(
        allowed_origins=["http://localhost"], enable_cors=False
    )
    monkeypatch.setattr(
        server_module, "is_loopback_request", lambda _c: True
    )
    return TestClient(app)


def test_backfill_status_happy(monkeypatch) -> None:
    """GET backfill/status returns cooldown state."""
    client = _client(monkeypatch)
    resp = client.get("/api/v1/llm/rag/backfill/status")
    assert resp.status_code == 200
    data = resp.json()
    assert "cooldown_seconds" in data
    assert "last_runs" in data


def test_backfill_post_happy(monkeypatch, tmp_path) -> None:
    """POST backfill completes for a tenant (happy)."""
    import os
    from airunner_services.database import reset_engine, setup_database

    db_url = f"sqlite:///{tmp_path / 'bf.sqlite'}"
    monkeypatch.setenv("AIRUNNER_DATABASE_URL", db_url)
    monkeypatch.setenv("AIRUNNER_DISABLE_DB_SETUP_CACHE", "1")
    reset_engine()
    setup_database()
    # Clear cooldown for isolation.
    from airunner_services.api.routes import (
        llm_backfill_routes as routes,
    )

    routes._LAST_RUN.clear()
    client = _client(monkeypatch)
    resp = client.post(
        "/api/v1/llm/rag/backfill",
        json={"tenant_key": "test-tenant", "batch_size": 10},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] in ("completed", "cooldown")
    assert "total_embedded" in data
    assert data["tenant_key"] == "test-tenant"


def test_backfill_rejects_bad_batch_size() -> None:
    """Batch size out of bounds is a 422 (sad)."""
    with pytest.raises(ValidationError):
        BackfillRequest(batch_size=0)
    with pytest.raises(ValidationError):
        BackfillRequest(batch_size=1000)


def test_backfill_post_rejects_missing_body_bad_type(
    monkeypatch,
) -> None:
    """Invalid JSON shape is a 422, never a 500 (bad)."""
    client = _client(monkeypatch)
    resp = client.post(
        "/api/v1/llm/rag/backfill",
        json={"batch_size": "not-a-number"},
    )
    assert resp.status_code == 422


def test_backfill_tenant_isolation(monkeypatch, tmp_path) -> None:
    """Different tenant keys have independent cooldowns."""
    from airunner_services.database import reset_engine, setup_database
    from airunner_services.api.routes import (
        llm_backfill_routes as routes,
    )

    db_url = f"sqlite:///{tmp_path / 'bf2.sqlite'}"
    monkeypatch.setenv("AIRUNNER_DATABASE_URL", db_url)
    monkeypatch.setenv("AIRUNNER_DISABLE_DB_SETUP_CACHE", "1")
    reset_engine()
    setup_database()
    routes._LAST_RUN.clear()
    client = _client(monkeypatch)
    r1 = client.post(
        "/api/v1/llm/rag/backfill", json={"tenant_key": "tenant-a"}
    )
    assert r1.status_code == 200
    # Same tenant again within cooldown -> cooldown flag.
    r1b = client.post(
        "/api/v1/llm/rag/backfill", json={"tenant_key": "tenant-a"}
    )
    assert r1b.status_code == 200
    assert r1b.json()["status"] == "cooldown"
    assert r1b.json()["cooldown_active"] is True
    # Different tenant still runs.
    r2 = client.post(
        "/api/v1/llm/rag/backfill", json={"tenant_key": "tenant-b"}
    )
    assert r2.status_code == 200
    assert r2.json()["status"] == "completed"


def test_backfill_defaults() -> None:
    """Defaults keep prior callers working (additive)."""
    req = BackfillRequest()
    assert req.batch_size == 50
    assert req.scope == "all"
    assert req.tenant_key is None
