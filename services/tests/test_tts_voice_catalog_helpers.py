"""Unit tests for the TTS voice catalog extraction helpers.

_espeak_voice_catalog and _registry_voice_catalog were extracted
to keep list_voices within the long-function threshold. These
tests pin the model-type validation, the registry readiness
scan, and the deferred/model-type skips.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from airunner_services.api.routes.tts import (
    _espeak_voice_catalog,
    _registry_voice_catalog,
)


def _req():
    return SimpleNamespace(app=SimpleNamespace())


def test_espeak_rejects_unsupported_model():
    with pytest.raises(Exception) as excinfo:
        asyncio.run(_espeak_voice_catalog(_req(), "piper"))
    assert excinfo.value.status_code == 422


def test_registry_returns_first_ready_voices(monkeypatch):
    health = SimpleNamespace(
        status=SimpleNamespace(),
        metadata={
            "voice_ids": ["v1"],
            "model_type": "espeak",
            "capability_status": "ok",
        },
    )
    from airunner_services.api.routes import tts as tts_mod

    monkeypatch.setattr(
        tts_mod,
        "require_runtime_registry",
        lambda req: MagicMock(),
    )
    # Patch status READY via the module enum
    import airunner_services.api.routes.tts as mod

    original = mod.RuntimeHealthStatus

    class _ReadyStatus:
        READY = original.READY

    monkeypatch.setattr(mod, "RuntimeHealthStatus", _ReadyStatus)
    health.status = _ReadyStatus.READY

    def _resolve(*a, **kw):
        client = MagicMock()
        client.healthcheck.return_value = health
        return client

    mod.require_runtime_registry = lambda req: SimpleNamespace(
        resolve=_resolve
    )
    out = _registry_voice_catalog(_req())
    assert list(out.voices) == ["v1"]


def test_registry_skips_deferred_metadata(monkeypatch):
    health = SimpleNamespace(
        status=None,
        metadata={
            "voice_ids": ["v1"],
            "model_type": "openvoice",
            "capability_status": "deferred",
        },
    )
    from airunner_services.api.routes import tts as mod

    original = mod.RuntimeHealthStatus

    class _Status:
        READY = original.READY

    monkeypatch.setattr(mod, "RuntimeHealthStatus", _Status)
    health.status = _Status.READY
    mod.require_runtime_registry = lambda req: SimpleNamespace(
        resolve=lambda *a, **kw: SimpleNamespace(
            healthcheck=lambda: health
        )
    )
    with pytest.raises(Exception) as excinfo:
        _registry_voice_catalog(_req())
    assert excinfo.value.status_code == 503
