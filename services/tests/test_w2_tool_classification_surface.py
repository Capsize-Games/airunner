"""Contract tests for the tool-classification surface (W2-3)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from airunner_services.api import server as server_module
from airunner_services.api.routes.llm_contracts import (
    ToolClassifyRequest,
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


def test_classify_math_happy(monkeypatch) -> None:
    """A math prompt classifies to math (seeded subset)."""
    client = _client(monkeypatch)
    resp = client.post(
        "/api/v1/llm/tools/classify",
        json={"prompt": "calculate the sum of the equation"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert "math" in data["categories"]
    assert data["primary"] == data["categories"][0]
    assert set(data["seeded_categories"]) == {
        "math", "research", "search", "system"
    }
    assert set(data["categories"]) <= set(data["seeded_categories"])


def test_classify_search_and_fallback(monkeypatch) -> None:
    """Search prompts map to search; neutral text to system."""
    client = _client(monkeypatch)
    search = client.post(
        "/api/v1/llm/tools/classify",
        json={"prompt": "search the web for the latest news"},
    )
    assert search.status_code == 200
    assert "search" in search.json()["categories"]
    neutral = client.post(
        "/api/v1/llm/tools/classify", json={"prompt": "hello there"}
    )
    assert neutral.status_code == 200
    assert neutral.json()["categories"] == ["system"]


def test_classify_unknown_allowed_ignored(monkeypatch) -> None:
    """Unknown allowed categories are filtered, not leaked."""
    from airunner_services.api.routes import (
        llm_tool_classification_routes as routes,
    )

    categories, _scores = routes.classify_prompt(
        "calculate the sum", ["unknown_cat", "math"], 2
    )
    assert categories == ["math"]


def test_classify_rejects_empty_prompt(monkeypatch) -> None:
    """Whitespace-only prompt is a 400/422, never a 200."""
    client = _client(monkeypatch)
    resp = client.post(
        "/api/v1/llm/tools/classify", json={"prompt": "   "}
    )
    assert resp.status_code in (400, 422)
    assert resp.status_code != 200


def test_classify_rejects_overlong_prompt(monkeypatch) -> None:
    """Prompt over 16k chars is a 422 (bad)."""
    client = _client(monkeypatch)
    resp = client.post(
        "/api/v1/llm/tools/classify", json={"prompt": "x" * 16001}
    )
    assert resp.status_code == 422


def test_classify_contract_defaults() -> None:
    """Defaults keep prior callers working (additive)."""
    req = ToolClassifyRequest(prompt="hi")
    assert req.max_categories == 2
    assert req.allowed_categories is None
    with pytest.raises(Exception):
        ToolClassifyRequest(prompt="")
