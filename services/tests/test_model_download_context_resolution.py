"""Unit tests for ModelDownloadMixin._resolve_download_context.

The GGUF target-resolution body was extracted from
on_llm_model_download_required_signal to shrink it under the
long-function threshold. These tests pin the field passthrough,
the GGUF upgrade replacement, and the pending-convert side effect.
"""

import pytest

from airunner_services.llm.workers.mixins import model_download_mixin
from airunner_services.llm.workers.mixins.model_download_mixin import (
    ModelDownloadMixin,
)


class _Host(ModelDownloadMixin):
    class _Logger:
        def info(self, *a, **k):
            pass

        def debug(self, *a, **k):
            pass

        def error(self, *a, **k):
            pass

    logger = _Logger()

    def __init__(self):
        self._pending_convert_to_gguf = None
        self._download_dialog_showing = False


def _host():
    return _Host()


def test_plain_safetensors_passthrough(monkeypatch):
    monkeypatch.setattr(
        model_download_mixin.LLMProviderConfig,
        "resolve_download_target",
        lambda *a, **k: None,
    )
    host = _host()
    data = {
        "model_path": "/m",
        "model_name": "M",
        "repo_id": "org/model",
        "convert_to_gguf": True,
    }
    model_type, name, repo_id, gguf_filename, convert = (
        host._resolve_download_context(data, "llm")
    )
    assert model_type == "llm"
    assert name == "M"
    assert repo_id == "org/model"
    assert gguf_filename is None
    assert convert is True
    assert host._pending_convert_to_gguf is True


def test_gguf_resolution_upgrades_fields(monkeypatch):
    monkeypatch.setattr(
        model_download_mixin.LLMProviderConfig,
        "resolve_download_target",
        lambda *a, **k: {
            "model_type": "gguf",
            "repo_id": "org/gguf",
            "gguf_filename": "m-q4.gguf",
            "model_name": "M GGUF",
        },
    )
    host = _host()
    data = {"model_path": "/m", "repo_id": "org/model", "model_name": "M"}
    model_type, name, repo_id, gguf_filename, convert = (
        host._resolve_download_context(data, "llm")
    )
    assert model_type == "gguf"
    assert name == "M GGUF"
    assert repo_id == "org/gguf"
    assert gguf_filename == "m-q4.gguf"
    assert convert is False
    assert host._pending_convert_to_gguf is False


def test_non_gguf_resolution_does_not_upgrade(monkeypatch):
    monkeypatch.setattr(
        model_download_mixin.LLMProviderConfig,
        "resolve_download_target",
        lambda *a, **k: {"model_type": "safetensors"},
    )
    host = _host()
    data = {"model_path": "/m", "repo_id": "org/model", "model_name": "M"}
    model_type, name, repo_id, gguf_filename, convert = (
        host._resolve_download_context(data, "llm")
    )
    assert model_type == "llm"
    assert name == "M"
    assert repo_id == "org/model"
    assert gguf_filename is None


def test_defaults_fill_absent_fields(monkeypatch):
    monkeypatch.setattr(
        model_download_mixin.LLMProviderConfig,
        "resolve_download_target",
        lambda *a, **k: None,
    )
    host = _host()
    model_type, name, repo_id, gguf_filename, convert = (
        host._resolve_download_context({}, "llm")
    )
    assert name == "Unknown Model"
    assert repo_id == ""
    assert convert is False


def test_gui_delegate_short_circuits(monkeypatch):
    host = _host()
    monkeypatch.setattr(host, "_has_download_ui_delegate", lambda: True)
    requested = []
    monkeypatch.setattr(
        host,
        "_request_gui_download",
        lambda *a, **k: requested.append((a, k)) or True,
    )
    host._dispatch_model_download({"id": "m"}, "/p", "org/m", ["f"])
    assert requested
    assert host._download_dialog_showing is False


def test_gui_delegate_failure_aborts(monkeypatch):
    host = _host()
    monkeypatch.setattr(host, "_has_download_ui_delegate", lambda: True)
    monkeypatch.setattr(
        host, "_request_gui_download", lambda *a, **k: False
    )
    started = []
    monkeypatch.setattr(
        model_download_mixin.threading,
        "Thread",
        lambda **k: (_ for _ in ()).throw(Exception("no thread")),
    )
    host._dispatch_model_download({"id": "m"}, "/p", "org/m", None)


def test_headless_starts_thread_when_no_delegate(monkeypatch):
    host = _host()
    monkeypatch.setattr(host, "_has_download_ui_delegate", lambda: False)
    calls = {}

    class FakeThread:
        def __init__(self, target=None, args=(), daemon=None, name=None):
            calls["target"] = target
            calls["args"] = args
            calls["daemon"] = daemon
            calls["name"] = name

        def start(self):
            calls["started"] = True

    monkeypatch.setattr(model_download_mixin.threading, "Thread", FakeThread)
    host._dispatch_model_download({"id": "m"}, "/p", "org/m", ["f"])
    assert calls["started"] is True
    assert calls["daemon"] is True
    assert calls["name"] == "llm-headless-download"
    assert host._download_dialog_showing is True
