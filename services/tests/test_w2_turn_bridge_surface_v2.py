"""Contract tests for the extended per-turn bridge surface (additive).

Mirrors test_w2_turn_bridge_surface.py patterns. Covers the
v1-additive fields: concern/voice/events on accumulate, and
mode/min_score/include_bridge_state on retrieve. The semantic
mode is the documented deterministic token-overlap proxy (this
service has no embedding model), not FHE embedding similarity.
"""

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


def _accumulate(client, thread, **fields):
    payload = {"thread_id": thread, "role": "user", "content": "hello"}
    payload.update(fields)
    return client.post("/api/v1/llm/turns/accumulate", json=payload)


def test_accumulate_bridge_state_happy(monkeypatch) -> None:
    """Concern/voice/events are echoed and stored on the turn."""
    from airunner_services.api.routes import (
        llm_turn_bridge_routes as routes,
    )

    routes._clear_store()
    client = _client(monkeypatch)
    thread = f"turn-{uuid.uuid4().hex[:8]}"
    resp = _accumulate(
        client,
        thread,
        concern="gardening club",
        voice="see you next week",
        events=[{"type": "milestone", "text": "joined the club"}],
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["concern"] == "gardening club"
    assert data["voice"] == "see you next week"
    assert data["events"] == [
        {"type": "milestone", "text": "joined the club"}
    ]
    stored = routes._STORE[thread][-1]
    assert stored["concern"] == "gardening club"
    assert stored["voice"] == "see you next week"
    assert stored["events"][0]["text"] == "joined the club"


def test_accumulate_without_bridge_state_unchanged(
    monkeypatch,
) -> None:
    """Older payloads see no new keys (exclude_none unchanged)."""
    from airunner_services.api.routes import (
        llm_turn_bridge_routes as routes,
    )

    routes._clear_store()
    client = _client(monkeypatch)
    thread = f"turn-{uuid.uuid4().hex[:8]}"
    resp = _accumulate(client, thread)
    assert resp.status_code == 200
    data = resp.json()
    assert "concern" not in data
    assert "voice" not in data
    assert "events" not in data


def test_retrieve_semantic_with_state_happy(monkeypatch) -> None:
    """Semantic mode + bridge state returns stored concern/voice."""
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
            "concern": "dentist",
            "events": [{"type": "item_found", "text": "found keys"}],
        },
    )
    client.post(
        "/api/v1/llm/turns/accumulate",
        json={
            "thread_id": thread,
            "role": "user",
            "content": "hello world",
        },
    )
    resp = client.post(
        "/api/v1/llm/turns/retrieve",
        json={
            "thread_id": thread,
            "query": "dentist",
            "mode": "semantic",
            "include_bridge_state": True,
            "limit": 3,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["mode"] == "semantic"
    assert body["results"]
    top = body["results"][0]
    assert "dentist" in top["content"].lower()
    assert top["concern"] == "dentist"
    assert top["events"] == [
        {"type": "item_found", "text": "found keys"}
    ]


def test_retrieve_state_omitted_by_default(monkeypatch) -> None:
    """Without include_bridge_state, items carry no new keys."""
    from airunner_services.api.routes import (
        llm_turn_bridge_routes as routes,
    )

    routes._clear_store()
    client = _client(monkeypatch)
    thread = f"turn-{uuid.uuid4().hex[:8]}"
    _accumulate(
        client, thread, content="dentist tuesday", concern="dentist"
    )
    resp = client.post(
        "/api/v1/llm/turns/retrieve",
        json={"thread_id": thread, "query": "dentist"},
    )
    assert resp.status_code == 200
    top = resp.json()["results"][0]
    assert "concern" not in top
    assert "voice" not in top
    assert "events" not in top


def test_retrieve_min_score_filters(monkeypatch) -> None:
    """min_score at 1.0 keeps exact-overlap turns only."""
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
        json={
            "thread_id": thread,
            "role": "user",
            "content": "dentist only",
        },
    )
    resp = client.post(
        "/api/v1/llm/turns/retrieve",
        json={
            "thread_id": thread,
            "query": "appointment tuesday",
            "min_score": 1.0,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["total_turns"] == 2
    assert len(body["results"]) == 1
    assert "appointment" in body["results"][0]["content"]


def test_retrieve_semantic_matches_lexical_order(
    monkeypatch,
) -> None:
    """Semantic mode is the documented overlap proxy: same order."""
    from airunner_services.api.routes import (
        llm_turn_bridge_routes as routes,
    )

    routes._clear_store()
    client = _client(monkeypatch)
    thread = f"turn-{uuid.uuid4().hex[:8]}"
    for text in ("dentist appointment tuesday", "hello world"):
        client.post(
            "/api/v1/llm/turns/accumulate",
            json={
                "thread_id": thread,
                "role": "user",
                "content": text,
            },
        )
    lexical = client.post(
        "/api/v1/llm/turns/retrieve",
        json={"thread_id": thread, "query": "dentist"},
    ).json()
    semantic = client.post(
        "/api/v1/llm/turns/retrieve",
        json={
            "thread_id": thread,
            "query": "dentist",
            "mode": "semantic",
        },
    ).json()
    assert [r["turn_id"] for r in semantic["results"]] == [
        r["turn_id"] for r in lexical["results"]
    ]
    assert semantic["mode"] == "semantic"


def test_retrieve_rejects_bad_mode(monkeypatch) -> None:
    """Unknown mode is a 422 (bad)."""
    client = _client(monkeypatch)
    resp = client.post(
        "/api/v1/llm/turns/retrieve",
        json={"thread_id": "t", "query": "hi", "mode": "vector"},
    )
    assert resp.status_code == 422


def test_retrieve_rejects_bad_min_score(monkeypatch) -> None:
    """min_score outside 0..1 is a 422 (bad)."""
    client = _client(monkeypatch)
    low = client.post(
        "/api/v1/llm/turns/retrieve",
        json={"thread_id": "t", "query": "hi", "min_score": -0.5},
    )
    high = client.post(
        "/api/v1/llm/turns/retrieve",
        json={"thread_id": "t", "query": "hi", "min_score": 1.5},
    )
    assert low.status_code == 422
    assert high.status_code == 422


def test_accumulate_rejects_overlong_concern(
    monkeypatch,
) -> None:
    """Concern over 1000 chars is a 422 (bad)."""
    client = _client(monkeypatch)
    resp = _accumulate(
        client, "t", concern="x" * 1001
    )
    assert resp.status_code == 422


def test_accumulate_rejects_events_not_list(
    monkeypatch,
) -> None:
    """Non-list events is a 422 (bad)."""
    client = _client(monkeypatch)
    resp = _accumulate(
        client, "t", events="item_found"
    )
    assert resp.status_code == 422


def test_accumulate_rejects_too_many_events(
    monkeypatch,
) -> None:
    """More than 50 events is a 422 (bad)."""
    client = _client(monkeypatch)
    resp = _accumulate(
        client, "t", events=[{"type": "x"}] * 51
    )
    assert resp.status_code == 422


def test_retrieve_whitespace_query_rejected(
    monkeypatch,
) -> None:
    """Whitespace-only query is rejected (sad)."""
    client = _client(monkeypatch)
    resp = client.post(
        "/api/v1/llm/turns/retrieve",
        json={"thread_id": "t", "query": "   "},
    )
    assert resp.status_code in (400, 422)
    assert resp.status_code != 200


def test_turn_contract_defaults_extended() -> None:
    """New fields default to lexical/off; bad values raise."""
    req = TurnRetrieveRequest(query="hi")
    assert req.mode == "lexical"
    assert req.min_score == 0.0
    assert req.include_bridge_state is False
    with pytest.raises(Exception):
        TurnRetrieveRequest(query="hi", mode="vector")
    with pytest.raises(Exception):
        TurnRetrieveRequest(query="hi", min_score=2.0)
    with pytest.raises(Exception):
        TurnAccumulateRequest(
            role="user", content="hi", concern="x" * 1001
        )
