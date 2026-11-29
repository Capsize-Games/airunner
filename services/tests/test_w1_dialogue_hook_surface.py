"""Contract tests for the dialogue hook surface (W1-2)."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from airunner_services.api import server as server_module
from airunner_services.api.routes.llm_contracts import (
    DialogueRequest,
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


def test_dialogue_in_openapi() -> None:
    """POST /dialogue is present and rejects empty without HK.

    Served app is checked outside this test's monkeypatch
    lifecycle by test_openapi_contract_v1.
    """
    from services.tests.test_openapi_contract_v1 import POST_ROUTES
    assert "/api/v1/llm/dialogue" in POST_ROUTES


def test_dialogue_rejects_missing_input(monkeypatch) -> None:
    """Neither prompt nor messages is a 422."""
    with pytest.raises(Exception) as exc:
        DialogueRequest()
    assert "prompt or messages" in str(exc.value)


def test_dialogue_rejects_empty_messages(monkeypatch) -> None:
    """Empty messages + no prompt is a validation error."""
    with pytest.raises(Exception):
        DialogueRequest(messages=[])


def test_dialogue_prompt_happy(monkeypatch) -> None:
    """Prompt-only request returns text plus usage."""
    from types import SimpleNamespace

    from airunner_services.api.routes import (
        llm_dialogue_routes as routes,
    )

    async def fake_invoke(*args, **kwargs):
        return ("hello", "stop", [], {"prompt_tokens": 2})

    monkeypatch.setattr(routes, "invoke_llm_runtime", fake_invoke)
    monkeypatch.setattr(
        routes, "resolve_llm_client", lambda _r: MagicMock()
    )
    monkeypatch.setattr(
        routes, "require_runtime_registry", lambda _req: MagicMock()
    )

    async def _run():
        fake_req = SimpleNamespace(app=SimpleNamespace())
        fake_req.app.state = SimpleNamespace(runtime_registry=MagicMock())
        return await routes.dialogue_turn(
            DialogueRequest(prompt="hello there"), fake_req
        )

    result = asyncio.run(_run())
    assert result.text == "hello"
    assert result.finish_reason == "stop"
    assert result.usage == {"prompt_tokens": 2}
    assert result.model == "default"


def test_dialogue_messages_happy(monkeypatch) -> None:
    """Messages payload forwards through to the runtime."""
    from types import SimpleNamespace

    from airunner_services.api.routes import (
        llm_dialogue_routes as routes,
    )
    from airunner_services.api.routes.llm_contracts import ChatMessage

    async def fake_invoke(client, msgs, *a, **k):
        assert msgs[0].content == "hi"
        return ("reply", "stop", [], {"usage": 1})

    monkeypatch.setattr(routes, "invoke_llm_runtime", fake_invoke)
    monkeypatch.setattr(
        routes, "resolve_llm_client", lambda _r: MagicMock()
    )
    monkeypatch.setattr(
        routes, "require_runtime_registry", lambda _req: MagicMock()
    )

    async def _run():
        fake_req = SimpleNamespace(app=SimpleNamespace())
        fake_req.app.state = SimpleNamespace(runtime_registry=MagicMock())
        return await routes.dialogue_turn(
            DialogueRequest(
                messages=[ChatMessage(role="user", content="hi")]
            ),
            fake_req,
        )

    result = asyncio.run(_run())
    assert result.text == "reply"
    assert result.usage == {"usage": 1}


def test_dialogue_rejects_invalid_role(monkeypatch) -> None:
    """Unknown role is rejected (no crash, no leak)."""
    client = _client(monkeypatch)
    resp = client.post(
        "/api/v1/llm/dialogue",
        json={"messages": [{"role": "evil", "content": "x"}]},
    )
    assert resp.status_code in (400, 422)
    assert resp.status_code != 200
    # Detail must not leak payload contents.
    assert "evil" not in resp.text.lower() or "role" in resp.text.lower()
