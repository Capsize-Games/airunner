"""Contract tests for world-tick scheduling surface (W2)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from airunner_services.api import server as server_module
from airunner_services.api.routes import (
    world_tick_routes as world_routes,
)
from airunner_services.api.routes.llm_contracts import (
    WorldTickRequest,
)
from airunner_services.api.server import create_app

TICK = "/api/v1/world/tick"
STATUS = "/api/v1/world/status"
SCHEDULE = "/api/v1/world/schedule"


def _client(monkeypatch):
    monkeypatch.setenv("AIRUNNER_API_KEY", "")
    monkeypatch.setenv("AIRUNNER_INSECURE_NO_AUTH", "1")
    app = create_app(
        allowed_origins=["http://localhost"], enable_cors=False
    )
    monkeypatch.setattr(
        server_module, "is_loopback_request", lambda _c: True
    )
    world_routes._clear_store()
    return TestClient(app)


def test_tick_happy(monkeypatch) -> None:
    """One tick ticks due bots and skips frozen ones."""
    client = _client(monkeypatch)
    resp = client.post(
        TICK,
        json={
            "chatbots": [
                {"chatbot_id": 7, "tier": "active"},
                {"chatbot_id": 9, "tier": "frozen"},
            ]
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["tick"] == 1
    assert data["clock_seconds"] == 300.0
    assert data["num_bots"] == 2
    assert data["num_ticked"] == 1
    by_id = {row["chatbot_id"]: row for row in data["results"]}
    assert by_id[7]["ticked"] is True
    assert by_id[9]["ticked"] is False
    assert by_id[9]["skipped_reason"] == "frozen"


def test_tick_interval_gating(monkeypatch) -> None:
    """A bot inside its tier interval skips on the next tick."""
    client = _client(monkeypatch)
    body = {"chatbots": [{"chatbot_id": 7, "tier": "quiet"}]}
    assert client.post(TICK, json=body).status_code == 200
    resp = client.post(TICK, json=body)
    assert resp.status_code == 200
    assert resp.json()["results"][0]["ticked"] is False
    assert (
        resp.json()["results"][0]["skipped_reason"]
        == "interval_not_elapsed"
    )
    resp = client.post(
        TICK, json=dict(body, tick_seconds=86400.0)
    )
    assert resp.status_code == 200
    assert resp.json()["results"][0]["ticked"] is True


def test_status_happy(monkeypatch) -> None:
    """Status reports tick count, tiers, and last ticks."""
    client = _client(monkeypatch)
    assert client.post(
        SCHEDULE, json={"chatbot_id": 7, "tier": "active"}
    ).status_code == 200
    assert client.post(
        TICK,
        json={"chatbots": [{"chatbot_id": 7, "tier": "active"}]},
    ).status_code == 200
    resp = client.get(STATUS)
    assert resp.status_code == 200
    data = resp.json()
    assert data["tick"] == 1
    assert data["num_scheduled"] == 1
    assert data["tiers"]["active"] == 1
    assert data["tiers"]["frozen"] == 0
    assert data["last_tick_by_bot"] == {"7": 300.0}


def test_schedule_happy(monkeypatch) -> None:
    """Schedule registers the tier interval and replaces on re-id."""
    client = _client(monkeypatch)
    resp = client.post(
        SCHEDULE,
        json={
            "schedule_id": "s-1",
            "chatbot_id": 3,
            "tier": "quiet",
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["schedule_id"] == "s-1"
    assert data["interval_seconds"] == 21600.0
    resp = client.post(
        SCHEDULE,
        json={
            "schedule_id": "s-1",
            "chatbot_id": 3,
            "tier": "dormant",
        },
    )
    assert resp.status_code == 200
    assert resp.json()["interval_seconds"] == 86400.0
    assert client.get(STATUS).json()["num_scheduled"] == 1


def test_tick_contract_defaults() -> None:
    """Defaults keep the tick request bounded and additive."""
    req = WorldTickRequest()
    assert req.chatbots == []
    assert req.tick_seconds is None


def test_tick_unknown_tier_400(monkeypatch) -> None:
    """An unknown tier name is rejected, not silently skipped."""
    client = _client(monkeypatch)
    resp = client.post(
        TICK, json={"chatbots": [{"chatbot_id": 7, "tier": "bogus"}]}
    )
    assert resp.status_code == 400


def test_tick_negative_bot_422(monkeypatch) -> None:
    """A negative chatbot id fails validation (bad input)."""
    client = _client(monkeypatch)
    resp = client.post(
        TICK, json={"chatbots": [{"chatbot_id": -1, "tier": "active"}]}
    )
    assert resp.status_code == 422


def test_schedule_frozen_400(monkeypatch) -> None:
    """Frozen tier has no interval and cannot be scheduled."""
    client = _client(monkeypatch)
    resp = client.post(
        SCHEDULE, json={"chatbot_id": 7, "tier": "frozen"}
    )
    assert resp.status_code == 400


def test_schedule_unknown_tier_400(monkeypatch) -> None:
    """An unknown schedule tier is rejected."""
    client = _client(monkeypatch)
    resp = client.post(
        SCHEDULE, json={"chatbot_id": 7, "tier": "hyper"}
    )
    assert resp.status_code == 400


def test_tick_empty_is_noop(monkeypatch) -> None:
    """A tick with no bots still advances the clock."""
    client = _client(monkeypatch)
    resp = client.post(TICK, json={})
    assert resp.status_code == 200
    data = resp.json()
    assert data["num_bots"] == 0
    assert data["num_ticked"] == 0
    assert data["tick"] == 1
