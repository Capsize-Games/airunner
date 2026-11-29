"""Contract tests for the per-turn bridge surface (W2-2)."""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from airunner_services.api import server as server_module
from airunner_services.api.routes.llm_contracts import (
    TurnAccumulateRequest,
    TurnRetrieveRequest,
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


def test_turn_accumulate_happy(monkeypatch) -> None:
    """POST accumulate returns a turn id plus context."""
    from airunner_services.api.routes import (
        llm_turn_bridge_routes as routes,
    )

    routes._clear_store()
    client = _client(monkeypatch)
    thread = f"turn-{uuid.uuid4().hex[:8]}"
    resp = client.post(
        "/api/v1/llm/turns/accumulate",
        json={"thread_id": thread, "role": "user", "content": "hello"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["turn_id"]
    assert data["thread_key"] == thread
    assert data["total_turns"] == 1
    assert "hello" in data["accumulated_context"]


def test_turn_retrieve_happy(monkeypatch) -> None:
    """Retrieve ranks the matching turn first."""
    from airunner_services.api.routes import (
        llm_turn_bridge_routes as routes,
    )

    routes._clear_store()
    client = _client(monkeypatch)
    thread = f"turn-{uuid.uuid4().hex[:8]}"
    client.post(
        "/api/v1/llm/turns/accumulate",
        json={
            "thread_id": thread,
            "role": "user",
            "content": "dentist appointment tuesday",
        },
    )
    client.post(
        "/api/v1/llm/turns/accumulate",
        json={"thread_id": thread, "role": "user", "content": "hello world"},
    )
    resp = client.post(
        "/api/v1/llm/turns/retrieve",
        json={"thread_id": thread, "query": "dentist", "limit": 3},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["total_turns"] == 2
    assert body["results"]
    top = body["results"][0]
    assert "dentist" in top["content"].lower()
    assert top["score"] > 0


def test_turn_retrieve_unknown_thread_empty(monkeypatch) -> None:
    """Unknown thread is an empty result, never a 500."""
    from airunner_services.api.routes import (
        llm_turn_bridge_routes as routes,
    )

    routes._clear_store()
    client = _client(monkeypatch)
    resp = client.post(
        "/api/v1/llm/turns/retrieve",
        json={"thread_id": "never-saved", "query": "anything"},
    )
    assert resp.status_code == 200
    assert resp.json()["results"] == []
    assert resp.json()["total_turns"] == 0


def test_turn_accumulate_rejects_empty_content(monkeypatch) -> None:
    """Whitespace-only content is rejected (sad)."""
    client = _client(monkeypatch)
    resp = client.post(
        "/api/v1/llm/turns/accumulate",
        json={"thread_id": "t", "role": "user", "content": "   "},
    )
    assert resp.status_code in (400, 422)
    assert resp.status_code != 200


def test_turn_retrieve_rejects_overlong_query(monkeypatch) -> None:
    """Query over 4000 chars is a 422 (bad)."""
    client = _client(monkeypatch)
    resp = client.post(
        "/api/v1/llm/turns/retrieve",
        json={"thread_id": "t", "query": "x" * 4001},
    )
    assert resp.status_code == 422


def test_turn_contract_defaults() -> None:
    """Accumulate needs role+content; retrieve has defaults."""
    with pytest.raises(Exception):
        TurnAccumulateRequest(role="", content="")
    req = TurnRetrieveRequest(query="hi")
    assert req.limit == 3
    with pytest.raises(Exception):
        TurnRetrieveRequest(query="   ")
