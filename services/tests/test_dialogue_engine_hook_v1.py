"""Tests for the caller-side engine dialogue hook (P3 wave 3).

The engine server already serves POST /api/v1/llm/dialogue
(see test_w1_dialogue_hook_surface.py); these tests cover the
caller side only: LLMSettings flag, provider runtime config,
ChatModelFactory builder, and the delegating model.
"""

from __future__ import annotations

import pytest
from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)

from airunner_services.llm.adapters import chat_engine_dialogue as ed
from airunner_services.llm.adapters.chat_engine_dialogue import (
    EngineDialogueModel,
    messages_payload,
)
from airunner_services.llm.adapters.chat_model_factory import (
    ChatModelFactory,
)
from airunner_services.llm.adapters.chat_model_factory_helpers import (
    build_provider_runtime_config,
    validate_engine_base_url,
)
from airunner_services.llm.llm_settings import LLMSettings


class _FakeResponse:
    """Minimal httpx response double."""

    def __init__(self, data=None, *, error=None):
        self._data = data or {}
        self._error = error

    def raise_for_status(self):
        """Raise the canned error, if any."""
        if self._error is not None:
            raise self._error

    def json(self):
        """Return the canned payload."""
        return self._data


def _capture(monkeypatch, response=None, *, error=None):
    seen = {}

    def _fake_post(url, **kwargs):
        seen["url"] = url
        seen["kwargs"] = kwargs
        if error is not None:
            raise error
        return response or _FakeResponse()

    monkeypatch.setattr(ed.httpx, "post", _fake_post)
    return seen


def test_settings_default_off() -> None:
    """Engine hook defaults off; legacy routing is untouched."""
    settings = LLMSettings()
    assert settings.use_engine is False
    assert settings.engine_base_url == ""
    assert settings.engine_api_key == ""
    assert settings.use_api is False
    assert (
        build_provider_runtime_config(settings, None).provider
        == "local"
    )


def test_engine_wins_over_local_flag() -> None:
    """Explicit engine opt-in beats the default local flag."""
    settings = LLMSettings()
    settings.use_engine = True
    settings.engine_base_url = "http://engine:9000"
    assert settings.use_api is True
    runtime = build_provider_runtime_config(settings, None)
    assert runtime.provider == "engine"
    assert runtime.engine_base_url == "http://engine:9000"
    assert runtime.engine_api_key == ""


def test_engine_requires_base_url() -> None:
    """use_engine with no URL is a configuration error."""
    settings = LLMSettings()
    settings.use_engine = True
    with pytest.raises(ValueError, match="engine_base_url"):
        build_provider_runtime_config(settings, None)


@pytest.mark.parametrize("url", [
    "ftp://engine:9000",
    "http://user:pass@engine:9000",
    "",
])
def test_validate_rejects_bad_urls(url: str) -> None:
    """Non-http(s), userinfo, or empty URLs are rejected."""
    with pytest.raises(ValueError):
        validate_engine_base_url(url)


def test_validate_strips_trailing_slash() -> None:
    """Trailing slashes are removed before path joins."""
    assert (
        validate_engine_base_url("http://engine:9000/")
        == "http://engine:9000"
    )


def test_factory_builds_engine_model() -> None:
    """create_from_settings returns the delegating model."""
    settings = LLMSettings()
    settings.use_engine = True
    settings.engine_base_url = "http://engine:9000/"
    settings.engine_api_key = "key"
    model = ChatModelFactory.create_from_settings(settings)
    assert isinstance(model, EngineDialogueModel)
    assert model.engine_base_url == "http://engine:9000"
    assert model.engine_api_key == "key"
    assert model._llm_type == "engine-dialogue"


def test_factory_rejects_invalid_engine_url() -> None:
    """Invalid engine URLs fail at build time, not mid-turn."""
    with pytest.raises(ValueError):
        ChatModelFactory.create_engine_model("ftp://engine:9000")


def test_generate_happy(monkeypatch) -> None:
    """One turn POSTs messages and returns text plus usage."""
    seen = _capture(
        monkeypatch,
        _FakeResponse({
            "text": "hello there",
            "finish_reason": "stop",
            "usage": {"prompt_tokens": 2},
            "model": "default",
        }),
    )
    model = EngineDialogueModel(
        engine_base_url="http://engine:9000", engine_api_key="k"
    )
    result = model._generate([
        SystemMessage(content="be nice"),
        HumanMessage(content="hello"),
    ])
    assert seen["url"] == "http://engine:9000/api/v1/llm/dialogue"
    assert seen["kwargs"]["headers"] == {
        "Authorization": "Bearer k"
    }
    payload = seen["kwargs"]["json"]
    assert payload["messages"] == [
        {"role": "system", "content": "be nice"},
        {"role": "user", "content": "hello"},
    ]
    assert "model" not in payload
    generation = result.generations[0]
    assert generation.message.content == "hello there"
    assert generation.generation_info["finish_reason"] == "stop"
    assert generation.generation_info["usage"] == {
        "prompt_tokens": 2
    }


def test_generate_sends_model_name(monkeypatch) -> None:
    """A configured model name is forwarded to the hook."""
    seen = _capture(monkeypatch, _FakeResponse({"text": "x"}))
    model = EngineDialogueModel(
        model_name="m", engine_base_url="http://engine:9000"
    )
    model._generate([HumanMessage(content="hi")])
    assert seen["kwargs"]["json"]["model"] == "m"


def test_generate_transport_failure(monkeypatch) -> None:
    """Transport errors raise instead of returning empty text."""
    _capture(monkeypatch, error=ConnectionError("down"))
    model = EngineDialogueModel(
        engine_base_url="http://engine:9000"
    )
    with pytest.raises(
        RuntimeError, match="Engine dialogue request failed"
    ):
        model._generate([HumanMessage(content="hi")])


def test_generate_http_error(monkeypatch) -> None:
    """Non-2xx responses raise instead of returning empty text."""
    _capture(
        monkeypatch,
        _FakeResponse({}, error=RuntimeError("500 from engine")),
    )
    model = EngineDialogueModel(
        engine_base_url="http://engine:9000"
    )
    with pytest.raises(
        RuntimeError, match="Engine dialogue request failed"
    ):
        model._generate([HumanMessage(content="hi")])


def test_generate_missing_text(monkeypatch) -> None:
    """A payload without text is an error, not an empty reply."""
    _capture(monkeypatch, _FakeResponse({"finish_reason": "stop"}))
    model = EngineDialogueModel(
        engine_base_url="http://engine:9000"
    )
    with pytest.raises(
        RuntimeError, match="missing text"
    ):
        model._generate([HumanMessage(content="hi")])


def test_messages_payload_skips_tool_turns() -> None:
    """Tool turns are not forwarded (no role on the wire)."""
    payload = messages_payload([
        HumanMessage(content="q"),
        ToolMessage(content="t", tool_call_id="1"),
        AIMessage(content="a"),
    ])
    assert payload == [
        {"role": "user", "content": "q"},
        {"role": "assistant", "content": "a"},
    ]


def test_stream_yields_single_chunk(monkeypatch) -> None:
    """Streaming collapses to one chunk carrying the full text."""
    _capture(monkeypatch, _FakeResponse({"text": "word"}))
    model = EngineDialogueModel(
        engine_base_url="http://engine:9000"
    )
    chunks = list(model._stream([HumanMessage(content="hi")]))
    assert len(chunks) == 1
    assert chunks[0].message.content == "word"
