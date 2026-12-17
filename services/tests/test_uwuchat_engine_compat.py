"""Tests for UwUChat browser/local-engine compatibility on AI Runner."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from airunner_services.api.routes.legacy_openai_compat import (
    _extract_prompt_and_system,
)
from airunner_services.api.server import create_app


class TestUwUChatCorsAndPna:
    """CORS and Chrome Private Network Access checks for uwuchat.com."""

    def test_uwuchat_origin_preflight_allows_cors_and_pna(self) -> None:
        app = create_app(enable_cors=True)
        client = TestClient(app)
        resp = client.options(
            "/v1/models",
            headers={
                "Origin": "https://uwuchat.com",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": (
                    "authorization, x-airunner-token"
                ),
                "Access-Control-Request-Private-Network": "true",
            },
        )
        assert resp.status_code == 200
        assert (
            resp.headers.get("access-control-allow-origin")
            == "https://uwuchat.com"
        )
        assert (
            resp.headers.get("access-control-allow-private-network") == "true"
        )

    def test_untrusted_origin_rejected_for_cors_and_pna(self) -> None:
        app = create_app(enable_cors=True)
        client = TestClient(app)
        resp = client.options(
            "/v1/models",
            headers={
                "Origin": "https://evil.example",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Private-Network": "true",
            },
        )
        assert resp.status_code == 400
        assert resp.headers.get("access-control-allow-origin") is None

    def test_env_cors_origins_and_wildcard_rejection(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(
            "AIRUNNER_CORS_ORIGINS", "https://staging.uwuchat.com/"
        )
        app = create_app(enable_cors=True)
        assert any(
            origin == "https://staging.uwuchat.com"
            for origin in app.state.allowed_origins
        )

        monkeypatch.setenv("AIRUNNER_CORS_ORIGINS", "*")
        with pytest.raises(ValueError, match="wildcard CORS"):
            create_app(enable_cors=True)

    def test_unauthenticated_models_request_still_requires_token(
        self,
    ) -> None:
        app = create_app(enable_cors=True)
        client = TestClient(app)
        resp = client.get(
            "/v1/models", headers={"Origin": "https://uwuchat.com"}
        )
        assert resp.status_code == 401


class TestOpenAICompatMultiTurn:
    """Multi-turn transcript rendering on /v1/chat/completions."""

    def test_single_turn_preserves_exact_prompt(self) -> None:
        prompt, system = _extract_prompt_and_system(
            [
                {"role": "system", "content": "Be helpful."},
                {"role": "user", "content": "Hello"},
            ]
        )
        assert system == "Be helpful."
        assert prompt == "Hello"

    def test_multi_turn_retains_prior_context(self) -> None:
        prompt, system = _extract_prompt_and_system(
            [
                {"role": "system", "content": "You are UwU."},
                {"role": "user", "content": "My favorite tea is sencha."},
                {"role": "assistant", "content": "Sencha is delicious!"},
                {"role": "user", "content": "What tea did I mention?"},
            ]
        )
        assert system == "You are UwU."
        assert "My favorite tea is sencha." in prompt
        assert "Sencha is delicious!" in prompt
        assert prompt.endswith("User: What tea did I mention?")
