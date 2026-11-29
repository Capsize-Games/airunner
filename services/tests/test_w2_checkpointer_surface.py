"""Contract tests for the checkpointer persistence surface (W2-1)."""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from airunner_services.api import server as server_module
from airunner_services.api.routes.llm_contracts import (
    CheckpointSaveRequest,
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


def test_checkpoint_save_happy(monkeypatch) -> None:
    """POST save returns saved plus a checkpoint id."""
    from airunner_services.api.routes import (
        llm_checkpointer_routes as routes,
    )

    routes._clear_store()
    client = _client(monkeypatch)
    thread = f"thread-{uuid.uuid4().hex[:8]}"
    resp = client.post(
        "/api/v1/llm/checkpoint/save",
        json={
            "thread_id": thread,
            "checkpoint": {"v": 1, "id": "ck-1"},
            "metadata": {"step": 2},
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["saved"] is True
    assert data["thread_id"] == thread
    assert data["checkpoint_id"] == "ck-1"


def test_checkpoint_roundtrip_happy(monkeypatch) -> None:
    """Save then load returns the same checkpoint."""
    from airunner_services.api.routes import (
        llm_checkpointer_routes as routes,
    )

    routes._clear_store()
    client = _client(monkeypatch)
    thread = f"thread-{uuid.uuid4().hex[:8]}"
    saved = client.post(
        "/api/v1/llm/checkpoint/save",
        json={
            "thread_id": thread,
            "checkpoint": {"channel_values": {"messages": ["hi"]}},
            "metadata": {"source": "update"},
        },
    )
    assert saved.status_code == 200
    checkpoint_id = saved.json()["checkpoint_id"]
    loaded = client.get(
        "/api/v1/llm/checkpoint/load",
        params={"thread_id": thread},
    )
    assert loaded.status_code == 200
    body = loaded.json()
    assert body["exists"] is True
    assert body["checkpoint"] == {"channel_values": {"messages": ["hi"]}}
    assert body["checkpoint_id"] == checkpoint_id
    assert body["metadata"] == {"source": "update"}


def test_checkpoint_load_missing_is_not_404(monkeypatch) -> None:
    """Unknown thread is exists=false, never a 500."""
    from airunner_services.api.routes import (
        llm_checkpointer_routes as routes,
    )

    routes._clear_store()
    client = _client(monkeypatch)
    resp = client.get(
        "/api/v1/llm/checkpoint/load",
        params={"thread_id": "never-saved-thread"},
    )
    assert resp.status_code == 200
    assert resp.json()["exists"] is False


def test_checkpoint_save_rejects_empty_thread(monkeypatch) -> None:
    """Whitespace-only thread_id is rejected (sad)."""
    client = _client(monkeypatch)
    resp = client.post(
        "/api/v1/llm/checkpoint/save",
        json={"thread_id": "   ", "checkpoint": {"v": 1}},
    )
    assert resp.status_code in (400, 422)
    assert resp.status_code != 200


def test_checkpoint_save_rejects_overlong_thread(monkeypatch) -> None:
    """Thread id over 256 chars is a 422 (bad)."""
    client = _client(monkeypatch)
    resp = client.post(
        "/api/v1/llm/checkpoint/save",
        json={"thread_id": "x" * 257, "checkpoint": {"v": 1}},
    )
    assert resp.status_code == 422


def test_checkpoint_clear_removes(monkeypatch) -> None:
    """DELETE drops the stored checkpoint."""
    from airunner_services.api.routes import (
        llm_checkpointer_routes as routes,
    )

    routes._clear_store()
    client = _client(monkeypatch)
    thread = f"thread-{uuid.uuid4().hex[:8]}"
    client.post(
        "/api/v1/llm/checkpoint/save",
        json={"thread_id": thread, "checkpoint": {"v": 1}},
    )
    cleared = client.delete(f"/api/v1/llm/checkpoint/{thread}")
    assert cleared.status_code == 200
    assert cleared.json()["deleted"] is True
    loaded = client.get(
        "/api/v1/llm/checkpoint/load",
        params={"thread_id": thread},
    )
    assert loaded.json()["exists"] is False


def test_checkpoint_contract_defaults() -> None:
    """Prior shape had no checkpointer fields; new ones are safe."""
    req = CheckpointSaveRequest(thread_id="t-1")
    assert req.checkpoint == {}
    assert req.metadata is None
    with pytest.raises(Exception):
        CheckpointSaveRequest(thread_id="   ")
