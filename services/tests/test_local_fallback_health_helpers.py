"""Unit tests for the local TTS health extraction helpers.

_espeak_health, _no_worker_health, and _worker_health were
extracted to keep healthcheck() within the long-function
threshold. These tests pin the three identity branches and the
status mapping.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from airunner_services.runtimes.contracts import RuntimeHealthStatus
from airunner_services.runtimes.local_fallback import (
    LocalFallbackTTSClient,
)


def _make_client():
    client = LocalFallbackTTSClient.__new__(LocalFallbackTTSClient)
    client._espeak_cli_renderer = MagicMock()
    client._espeak_cli_renderer.voice_ids = ("en-us", "fr")
    return client


def _health(metadata=None):
    health = MagicMock()
    health.metadata = dict(metadata or {})
    health.model_copy = MagicMock(
        side_effect=lambda update: update
    )
    return health


def test_espeak_health_marks_ready_with_voices():
    client = _make_client()
    health = _health({"base": 1})
    out = client._espeak_health(health)
    update = out
    assert update["status"] is RuntimeHealthStatus.READY
    assert update["metadata"]["model_type"] == "espeak"
    assert update["metadata"]["model_id"] == "espeak-ng-cli"
    assert update["metadata"]["voice_ids"] == ["en-us", "fr"]
    assert update["metadata"]["base"] == 1


def test_no_worker_health_passthrough(monkeypatch):
    monkeypatch.delenv("AIRUNNER_TTS_MODEL_TYPE", raising=False)
    client = _make_client()
    health = _health()
    assert client._no_worker_health(health) is health


def test_no_worker_health_deferred(monkeypatch):
    monkeypatch.setenv("AIRUNNER_TTS_MODEL_TYPE", "openvoice")
    client = _make_client()
    health = _health()
    out = client._no_worker_health(health)
    assert out["status"] is RuntimeHealthStatus.FAILED
    assert out["metadata"]["capability_status"] == "deferred"


def test_worker_health_unknown_status_passthrough():
    from airunner_common.contract_enums import ModelStatus

    client = _make_client()
    health = _health()
    worker = MagicMock()
    getter = MagicMock(return_value="UNKNOWN")
    out = client._worker_health(health, worker, getter)
    assert out is health


def test_worker_health_espeak_maps_ready():
    from airunner_common.contract_enums import ModelStatus

    client = _make_client()
    health = _health()
    worker = MagicMock()
    worker._active_tts_model = MagicMock(return_value="espeak")
    getter = MagicMock(return_value=ModelStatus.LOADED)
    out = client._worker_health(health, worker, getter)
    assert out["status"] is RuntimeHealthStatus.READY
    assert out["metadata"]["model_type"] == "espeak"


def test_worker_health_openvoice_reports_deferred():
    from airunner_common.contract_enums import ModelStatus

    client = _make_client()
    health = _health()
    worker = MagicMock()
    worker._active_tts_model = MagicMock(return_value="openvoice")
    getter = MagicMock(return_value=ModelStatus.LOADED)
    out = client._worker_health(health, worker, getter)
    assert out["status"] is RuntimeHealthStatus.FAILED
    assert out["metadata"]["capability_status"] == "deferred"
