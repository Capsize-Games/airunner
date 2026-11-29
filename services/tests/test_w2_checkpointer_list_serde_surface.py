"""Contract tests for checkpoint list/version/serde (additive v1)."""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from airunner_services.api import server as server_module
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

def _save(client, thread, checkpoint, metadata=None):
    payload = {"thread_id": thread, "checkpoint": checkpoint}
    if metadata is not None:
        payload["metadata"] = metadata
    return client.post("/api/v1/llm/checkpoint/save", json=payload)

def _thread(prefix="thread"):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"

def test_list_returns_latest_per_thread(monkeypatch) -> None:
    """POST list returns the latest checkpoint per thread."""
    from airunner_services.api.routes import (
        llm_checkpointer_routes as routes,
    )

    routes._clear_store()
    client = _client(monkeypatch)
    thread = _thread()
    _save(client, thread, {"v": 1, "id": "ck-1"})
    _save(client, thread, {"v": 1, "id": "ck-2"})
    other = _thread()
    _save(client, other, {"v": 1, "id": "ck-9"})
    resp = client.post(
        "/api/v1/llm/checkpoint/list",
        json={"thread_prefix": thread[:8]},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 1
    item = body["checkpoints"][0]
    assert item["thread_id"] == thread
    assert item["checkpoint_id"] == "ck-2"
    assert item["version_count"] == 2

def test_list_exact_thread_and_empty_prefix(monkeypatch) -> None:
    """Exact thread filter wins; unknown title lists none."""
    from airunner_services.api.routes import (
        llm_checkpointer_routes as routes,
    )

    routes._clear_store()
    client = _client(monkeypatch)
    thread = _thread()
    _save(client, thread, {"v": 1, "id": "ck-1"})
    exact = client.post(
        "/api/v1/llm/checkpoint/list", json={"thread_id": thread}
    )
    assert exact.json()["total"] == 1
    none = client.post(
        "/api/v1/llm/checkpoint/list", json={"thread_id": "never"}
    )
    assert none.status_code == 200
    assert none.json()["total"] == 0
    all_resp = client.post("/api/v1/llm/checkpoint/list", json={})
    assert all_resp.json()["total"] == 1

def test_versions_ordered_with_payloads(monkeypatch) -> None:
    """Versions return oldest-first with full checkpoint payloads."""
    from airunner_services.api.routes import (
        llm_checkpointer_routes as routes,
    )

    routes._clear_store()
    client = _client(monkeypatch)
    thread = _thread()
    _save(
        client,
        thread,
        {"channel_values": {"messages": ["one"]}},
        {"step": 1},
    )
    _save(
        client,
        thread,
        {"id": "ck-2", "channel_values": {"messages": ["two"]}},
        {"step": 2},
    )
    resp = client.post(
        "/api/v1/llm/checkpoint/versions", json={"thread_id": thread}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["exists"] is True
    assert body["count"] == 2
    assert len(body["versions"]) == 2
    assert body["versions"][0]["checkpoint"] == {
        "channel_values": {"messages": ["one"]}
    }
    assert body["versions"][1]["checkpoint_id"] == "ck-2"
    assert body["versions"][1]["metadata"] == {"step": 2}
    missing = client.post(
        "/api/v1/llm/checkpoint/versions",
        json={"thread_id": "never-saved"},
    )
    assert missing.json()["exists"] is False
    assert missing.json()["versions"] == []

def test_load_finds_historical_version(monkeypatch) -> None:
    """Load with checkpoint_id resolves any saved version."""
    from airunner_services.api.routes import (
        llm_checkpointer_routes as routes,
    )

    routes._clear_store()
    client = _client(monkeypatch)
    thread = _thread()
    _save(client, thread, {"id": "ck-1", "n": 1})
    _save(client, thread, {"id": "ck-2", "n": 2})
    loaded = client.get(
        "/api/v1/llm/checkpoint/load",
        params={"thread_id": thread, "checkpoint_id": "ck-1"},
    )
    assert loaded.json()["exists"] is True
    assert loaded.json()["checkpoint"]["n"] == 1
    unknown = client.get(
        "/api/v1/llm/checkpoint/load",
        params={"thread_id": thread, "checkpoint_id": "ck-x"},
    )
    assert unknown.json()["exists"] is False

def test_serde_roundtrip_preserves_type_and_content(
    monkeypatch,
) -> None:
    """Serialize then deserialize preserves type and content."""
    from airunner_services.api.routes import (
        llm_checkpointer_routes as routes,
    )

    routes._clear_store()
    client = _client(monkeypatch)
    minimal = [
        {"type": "human", "content": "hello"},
        {"type": "ai", "content": "reply", "name": "bot"},
        {
            "type": "ai",
            "content": "",
            "tool_calls": [
                {
                    "id": "1",
                    "name": "calc",
                    "args": {"a": 1},
                    "type": "tool_call",
                }
            ],
        },
        {"type": "tool", "content": "42", "tool_call_id": "1"},
        {"type": "system", "content": "sys"},
        {"type": "human", "content": [{"type": "text", "text": "a"}]},
    ]
    serialized = client.post(
        "/api/v1/llm/checkpoint/messages/serialize",
        json={"messages": minimal},
    )
    assert serialized.status_code == 200
    canonical = serialized.json()["messages"]
    assert canonical[0]["type"] == "human"
    assert canonical[0]["data"]["content"] == "hello"
    restored = client.post(
        "/api/v1/llm/checkpoint/messages/deserialize",
        json={"messages": canonical},
    )
    assert restored.status_code == 200
    out = restored.json()["messages"]
    assert len(out) == len(minimal)
    for want, got in zip(minimal, out):
        assert got["type"] == want["type"]
        assert got["content"] == want["content"]
    assert out[3]["tool_call_id"] == "1"

def test_serde_rejects_unknown_type(monkeypatch) -> None:
    """Unknown message type is a 400, never a 500 (bad)."""
    client = _client(monkeypatch)
    resp = client.post(
        "/api/v1/llm/checkpoint/messages/serialize",
        json={"messages": [{"type": "nope", "content": "x"}]},
    )
    assert resp.status_code == 400
    bad = client.post(
        "/api/v1/llm/checkpoint/messages/deserialize",
        json={
            "messages": [
                {"type": "nope", "data": {"content": "x", "type": "nope"}}
            ]
        },
    )
    assert bad.status_code == 400
    bad_content = client.post(
        "/api/v1/llm/checkpoint/messages/serialize",
        json={"messages": [{"type": "human", "content": 5}]},
    )
    assert bad_content.status_code == 400

def test_list_versions_reject_bad_filters(monkeypatch) -> None:
    """Blank ids and out-of-range limits are rejected (sad/bad)."""
    client = _client(monkeypatch)
    blank = client.post(
        "/api/v1/llm/checkpoint/versions",
        json={"thread_id": "   "},
    )
    assert blank.status_code in (400, 422)
    overlong = client.post(
        "/api/v1/llm/checkpoint/versions",
        json={"thread_id": "x" * 257},
    )
    assert overlong.status_code == 422
    bad_limit = client.post(
        "/api/v1/llm/checkpoint/list", json={"limit": 999}
    )
    assert bad_limit.status_code == 422
    bad_prefix = client.post(
        "/api/v1/llm/checkpoint/list", json={"thread_prefix": "   "}
    )
    assert bad_prefix.status_code in (400, 422)
    bad_threads = client.post(
        "/api/v1/llm/checkpoint/list",
        json={"thread_id": "x" * 257},
    )
    assert bad_threads.status_code == 422
    with pytest.raises(Exception):
        from airunner_services.api.routes.llm_contracts import (
            CheckpointListRequest,
        )

        CheckpointListRequest(limit=0)
