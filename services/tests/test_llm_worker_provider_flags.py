"""Provider-flag routing for the LLM generate worker (issue #2416).

`LLMModelPropertiesMixin.use_openrouter` was once a plain method, so
attribute-style reads were always truthy and every request took the
OpenRouter path. These tests pin the property contract per service.
"""

from __future__ import annotations

from types import SimpleNamespace

from airunner_services.workers.llm_generate_worker import (
    LLMModelPropertiesMixin,
)


class _Probe(LLMModelPropertiesMixin):
    """Minimal mixin host with stubbed generator settings."""

    def __init__(self, model_service: str) -> None:
        """Store one model service name for the probe."""
        self._service = model_service

    @property
    def llm_generator_settings(self) -> SimpleNamespace:
        """Return stubbed generator settings for the probe."""
        return SimpleNamespace(model_service=self._service)


def test_local_service_selects_local_path() -> None:
    """A local service must not read as OpenRouter or Ollama."""
    probe = _Probe("local")
    assert probe.use_openrouter is False
    assert probe.use_ollama is False


def test_openrouter_service_selects_openrouter() -> None:
    """An OpenRouter service must read as OpenRouter only."""
    probe = _Probe("openrouter")
    assert probe.use_openrouter is True
    assert probe.use_ollama is False


def test_ollama_service_selects_ollama() -> None:
    """An Ollama service must read as Ollama only."""
    probe = _Probe("ollama")
    assert probe.use_openrouter is False
    assert probe.use_ollama is True
