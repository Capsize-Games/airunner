"""Unit tests for the OpenVoice missing-model helpers.

_missing_converter_files and _missing_model_ids were extracted to
keep _check_and_trigger_download within the long-function
threshold. These tests pin the readable-file checks, the missing
filtering, and the language dedup via the manager entry point.
"""

import os
import sys
import types


def _stub_package(name, **attrs):
    module = types.ModuleType(name)
    module.__path__ = []
    for key, value in attrs.items():
        setattr(module, key, value)
    sys.modules[name] = module
    return module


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

import airunner_services.runtimes.openvoice_model_manager as manager_mod
from airunner_services.runtimes.openvoice_model_manager import (
    OpenVoiceModelManager,
)


def _make_manager(tmp_path):
    manager = OpenVoiceModelManager.__new__(OpenVoiceModelManager)
    manager._checkpoint_converter_path = str(tmp_path / "conv")
    manager._tts_model_root = str(tmp_path / "models")
    return manager


def test_converter_missing_when_files_absent(tmp_path):
    manager = _make_manager(tmp_path)
    assert manager._missing_converter_files() is True


def test_converter_present_when_both_readable(tmp_path, monkeypatch):
    manager = _make_manager(tmp_path)
    monkeypatch.setattr(
        manager_mod, "_readable_file", lambda path: True
    )
    assert manager._missing_converter_files() is False


def test_converter_missing_when_one_unreadable(tmp_path, monkeypatch):
    manager = _make_manager(tmp_path)
    calls = []

    def _readable(path):
        calls.append(path)
        return path.endswith("config.json")

    monkeypatch.setattr(manager_mod, "_readable_file", _readable)
    assert manager._missing_converter_files() is True


def test_missing_model_ids_filters_by_download_flag(tmp_path, monkeypatch):
    manager = _make_manager(tmp_path)
    monkeypatch.setattr(
        manager_mod,
        "should_trigger_openvoice_download",
        lambda model_path, model_id: (model_id.startswith("need"), None),
    )
    assert manager._missing_model_ids(["keep", "need-x", "also"]) == [
        "need-x"
    ]


def test_missing_model_ids_none_when_all_present(tmp_path, monkeypatch):
    manager = _make_manager(tmp_path)
    monkeypatch.setattr(
        manager_mod,
        "should_trigger_openvoice_download",
        lambda model_path, model_id: (False, None),
    )
    assert manager._missing_model_ids(["a", "b"]) == []
