"""Unit tests for the TTS generation extraction helpers.

_parse_generate_message and _resolve_generate_model were extracted
to keep _generate within the long-function threshold. These tests
pin the publication pre-check, the unwrap behavior, and the
model/deferred resolution.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import airunner_services.workers.tts_generator_worker as tts_mod
from airunner_services.workers.tts_generator_worker import (
    TTSGeneratorWorker,
)


def _make_worker(model_type="Espeak"):
    worker = TTSGeneratorWorker.__new__(TTSGeneratorWorker)
    worker.logger = MagicMock()
    return worker


def _with_settings(worker, model_type, monkeypatch):
    settings = SimpleNamespace(model_type=model_type)
    monkeypatch.setattr(
        TTSGeneratorWorker,
        "chatbot_voice_settings",
        property(lambda self: settings),
    )
    return worker


def test_parse_unwraps_dict_and_allows(monkeypatch):
    worker = _make_worker()
    monkeypatch.setattr(
        tts_mod,
        "evaluate_publication_fields",
        lambda fields: SimpleNamespace(allowed=True),
    )
    assert worker._parse_generate_message({"message": "hello"}) == "hello"


def test_parse_denies_when_policy_blocks(monkeypatch):
    worker = _make_worker()
    monkeypatch.setattr(
        tts_mod,
        "evaluate_publication_fields",
        lambda fields: SimpleNamespace(allowed=False),
    )
    assert worker._parse_generate_message("bad content") is None


def test_resolve_model_type(monkeypatch):
    worker = _with_settings(_make_worker(), "Espeak", monkeypatch)
    model, model_type = worker._resolve_generate_model()
    assert model == "Espeak"
    assert model_type is not None


def test_resolve_none_model_skips(monkeypatch):
    worker = _with_settings(_make_worker(), None, monkeypatch)
    model, model_type = worker._resolve_generate_model()
    assert model is None and model_type is None


def test_resolve_deferred_marks_failed(monkeypatch):
    from airunner_common.contract_enums import TTSModel

    worker = _with_settings(_make_worker(), TTSModel.OPENVOICE, monkeypatch)
    model, model_type = worker._resolve_generate_model()
    assert model is not None
    assert model_type is None
    assert worker._failed_model == model
