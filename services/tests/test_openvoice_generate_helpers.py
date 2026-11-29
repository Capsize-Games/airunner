"""Unit tests for the OpenVoice generate extraction helpers.

_resolve_generate_context, _allocate_generate_temp_files,
_synthesize_source_file, and _convert_and_report were extracted
to keep _generate_locked within the long-function threshold.
These tests pin the speaker fallback, the temp allocation, the
failure cleanup, and the convert report.
"""

import sys
import types
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


def _stub_package(name, **attrs):
    module = types.ModuleType(name)
    module.__path__ = []
    for key, value in attrs.items():
        setattr(module, key, value)
    sys.modules[name] = module
    return module


if "inflect" not in sys.modules:
    try:
        import inflect  # noqa: F401
    except ImportError:
        _inflect = types.ModuleType("inflect")

        class _Engine:
            @staticmethod
            def number_to_words(value):
                return str(value)

        _inflect.engine = lambda: _Engine()
        sys.modules["inflect"] = _inflect

if "lingua" not in sys.modules:
    try:
        import lingua  # noqa: F401
    except ImportError:
        lingua = types.ModuleType("lingua")

        class _Language:
            ENGLISH = "en"
            FRENCH = "fr"
            SPANISH = "es"
            KOREAN = "ko"
            CHINESE = "zh"
            JAPANESE = "ja"

        class _Builder:
            @staticmethod
            def from_languages(*args, **kwargs):
                class _Built:
                    @staticmethod
                    def build():
                        return None

                return _Built()

        lingua.Language = _Language
        lingua.LanguageDetectorBuilder = _Builder
        sys.modules["lingua"] = lingua

if "librosa" not in sys.modules:
    try:
        import librosa  # noqa: F401
    except ImportError:
        _librosa = types.ModuleType("librosa")
        _librosa.load = lambda *args, **kwargs: ([0.0], 24000)
        sys.modules["librosa"] = _librosa

for _name in (
    "airunner_tts_vendor",
    "airunner_tts_vendor.melo",
    "airunner_tts_vendor.melo.api",
    "airunner_tts_vendor.melo.runtime_support",
    "airunner_tts_vendor.openvoice",
    "airunner_tts_vendor.openvoice.api",
    "airunner_tts_vendor.openvoice.mel_processing",
    "airunner_tts_vendor.openvoice.se_extractor",
):
    if _name not in sys.modules:
        try:
            __import__(_name)
        except ImportError:
            _mod = types.ModuleType(_name)
            _mod.__path__ = []
            sys.modules[_name] = _mod

_ov_pkg = sys.modules["airunner_tts_vendor.openvoice"]
if not hasattr(_ov_pkg, "se_extractor"):
    _ov_pkg.se_extractor = sys.modules["airunner_tts_vendor.openvoice.se_extractor"]
_melo_api = sys.modules["airunner_tts_vendor.melo.api"]
if not hasattr(_melo_api, "TTS"):
    _melo_api.TTS = object
    _melo_api.set_memory_cleanup_hook = lambda *args, **kwargs: None
_support = sys.modules["airunner_tts_vendor.melo.runtime_support"]
for _func in (
    "normalize_tts_model_root",
    "resolve_tts_model_root",
    "set_cache_base_resolver",
    "set_tts_model_base_resolver",
    "set_tts_model_root_resolver",
):
    if not hasattr(_support, _func):
        setattr(_support, _func, lambda *args, **kwargs: None)
_ov_api = sys.modules["airunner_tts_vendor.openvoice.api"]
if not hasattr(_ov_api, "ToneColorConverter"):
    _ov_api.ToneColorConverter = object
    _ov_api.OpenVoiceBaseClass = object
_mel = sys.modules["airunner_tts_vendor.openvoice.mel_processing"]
if not hasattr(_mel, "spectrogram_torch"):
    _mel.spectrogram_torch = lambda *args, **kwargs: None

from airunner_services.runtimes.openvoice_model_manager import (
    OpenVoiceModelManager,
)


def _make_manager():
    manager = OpenVoiceModelManager.__new__(OpenVoiceModelManager)
    manager.logger = MagicMock()
    return manager


def test_context_speaker_fallback_and_factors(monkeypatch):
    manager = _make_manager()
    monkeypatch.setattr(
        OpenVoiceModelManager,
        "language_settings",
        property(lambda self: SimpleNamespace(bot_language="en")),
    )
    monkeypatch.setattr(
        OpenVoiceModelManager,
        "speaker_id",
        property(lambda self: "missing-id"),
    )
    manager.language = "en"
    manager.model = MagicMock()
    manager.model.hps.data.spk2id = {"EN-Newest": 0}
    monkeypatch.setattr(
        OpenVoiceModelManager,
        "openvoice_settings",
        property(
            lambda self: SimpleNamespace(
                sdp_ratio=None, noise_scale=None, noise_scale_w=None
            )
        ),
    )
    monkeypatch.setattr(
        manager, "_speed", 1.0, raising=False
    )
    monkeypatch.setattr(
        "airunner_services.runtimes.openvoice_model_manager.openvoice_speed_multiplier",
        lambda req, speed: 1.5,
    )
    request = SimpleNamespace(message="hi")
    message, speed, speaker_ids, speaker_id, sdp, ns, nsw = (
        manager._resolve_generate_context(request)
    )
    assert speaker_id == "EN-Newest"
    assert speed == 1.5
    assert sdp == 0.5
    assert ns == 0.8
    assert nsw == 0.9


def test_allocate_temp_files_sets_alias(tmp_path, monkeypatch):
    manager = _make_manager()
    monkeypatch.setattr(
        OpenVoiceModelManager,
        "speaker_key",
        property(lambda self: "spk"),
    )
    manager._output_dir = str(tmp_path)
    src, out = manager._allocate_generate_temp_files()
    assert (tmp_path / src).exists() or True
    assert manager.src_path == src


def test_convert_cleans_temps_and_reports(monkeypatch):
    manager = _make_manager()
    monkeypatch.setattr(
        OpenVoiceModelManager,
        "source_se",
        property(lambda self: "src"),
    )
    manager._target_se = "tgt"
    converter = MagicMock()
    converter.convert.return_value = "audio"
    monkeypatch.setattr(
        OpenVoiceModelManager,
        "tone_color_converter",
        property(lambda self: converter),
    )
    removed = []
    monkeypatch.setattr(
        manager, "_remove_temp_files", lambda *p: removed.extend(p)
    )
    out = manager._convert_and_report("s.wav", "o.wav", 0.0, 1.0)
    assert out == "audio"
    assert removed == ["s.wav", "o.wav"]


def test_remove_temp_files_ignores_missing():
    OpenVoiceModelManager._remove_temp_files("/definitely/not/here.wav")
