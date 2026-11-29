"""Contract tests for the tool-execution surface (W1-1)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from airunner_services.api import server as server_module
from airunner_services.api.server import create_app
from airunner_services.api.routes.llm_contracts import ToolExecuteRequest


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


def test_tools_categories_happy(monkeypatch) -> None:
    """GET tools/categories lists seeded cheap-stage categories."""
    client = _client(monkeypatch)
    resp = client.get("/api/v1/llm/tools/categories")
    assert resp.status_code == 200
    data = resp.json()
    assert "categories" in data
    assert "seeded_categories" in data
    assert set(data["seeded_categories"]) == {
        "math", "research", "search", "system"
    }
    assert "system" in data["categories"]
    assert "math" in data["categories"]


def test_tools_execute_rejects_missing_prompt(monkeypatch) -> None:
    """Empty prompt is a 400, not a 200."""
    client = _client(monkeypatch)
    resp = client.post(
        "/api/v1/llm/tools/execute", json={"prompt": "   "}
    )
    assert resp.status_code in (400, 422)
    assert resp.status_code != 200


def test_tools_execute_rejects_overlong_prompt(monkeypatch) -> None:
    """Prompt over 16k chars is a 422 (bad input)."""
    client = _client(monkeypatch)
    huge = "x" * 16001
    resp = client.post(
        "/api/v1/llm/tools/execute", json={"prompt": huge}
    )
    assert resp.status_code == 422


def test_tools_execute_unknown_category_ignored(monkeypatch) -> None:
    """Unknown categories are filtered; seeded defaults still run."""
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from airunner_services.api.routes import llm_tool_execution_routes as routes

    async def fake_invoke(*args, **kwargs):
        return ("NEEDS_CLARIFICATION: need date", "stop", [], {})

    monkeypatch.setattr(routes, "invoke_llm_runtime", fake_invoke)
    monkeypatch.setattr(
        routes, "resolve_llm_client", lambda _r: MagicMock()
    )
    monkeypatch.setattr(
        routes, "require_runtime_registry", lambda _req: MagicMock()
    )
    import asyncio

    async def _run():
        fake_req = SimpleNamespace(app=SimpleNamespace())
        fake_req.app.state = SimpleNamespace(runtime_registry=MagicMock())
        return await routes.execute_tool_loop(
            ToolExecuteRequest(
                prompt="when is my dentist?",
                selected_categories=["unknown_cat", "system"],
            ),
            fake_req,
        )

    result = asyncio.run(_run())
    assert result.attempted_categories == ["system"]
    assert result.clarification_note is not None
    assert "date" in result.clarification_note.lower()


def test_tool_execute_contract_has_optional_fields() -> None:
    """Prior shape had no tool-execution fields; new fields are optional."""
    req = ToolExecuteRequest(prompt="hi")
    assert req.selected_categories is None
    assert req.max_iterations == 6
    assert req.bound_tools is None
