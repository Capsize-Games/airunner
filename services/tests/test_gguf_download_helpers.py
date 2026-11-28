"""Unit tests for the GGUF download preparation helpers.

_prepare_gguf_download and _probe_gguf_file_size were extracted
to keep _download_gguf_model within the long-function threshold.
These tests pin the state reset, the path setup, and the size
probe defaults.
"""

from pathlib import Path
from unittest.mock import MagicMock

import pytest

import airunner_services.downloads.huggingface_download_worker as worker_mod
from airunner_services.downloads.huggingface_download_worker import (
    HuggingFaceDownloadWorker,
)


def _make_worker():
    worker = HuggingFaceDownloadWorker.__new__(HuggingFaceDownloadWorker)
    worker.logger = MagicMock()
    worker.is_cancelled = True
    worker._completed_files = {"old"}
    worker._failed_files = {"old"}
    worker._file_progress = {"old"}
    worker._file_sizes = {"old"}
    worker._file_threads = {"old"}
    worker._total_downloaded = 99
    worker._total_size = 99
    worker._prepare_temp_dir = MagicMock(return_value="/tmp/t")
    worker.emit_signal = MagicMock()
    return worker


def test_prepare_resets_state_and_paths(tmp_path):
    output_dir = tmp_path / "models"
    worker = _make_worker()
    model_path, temp_dir = worker._prepare_gguf_download(
        str(output_dir), "f.gguf", "repo"
    )
    assert model_path == output_dir
    assert temp_dir == "/tmp/t"
    assert worker.is_cancelled is False
    assert worker._completed_files == set()
    assert worker._total_downloaded == 0
    assert worker._model_path == output_dir
    assert output_dir.is_dir()
    worker.emit_signal.assert_called()


def test_probe_reads_content_length(monkeypatch):
    worker = _make_worker()
    response = MagicMock()
    response.headers = {"Content-Length": "1234"}
    mock_cm = MagicMock()
    mock_cm.__enter__.return_value = response
    monkeypatch.setattr(
        worker_mod,
        "_open_validated_hf_response",
        lambda *a: mock_cm,
    )
    size = worker._probe_gguf_file_size("r", "main", "f.gguf", "")
    assert size == 1234


def test_probe_defaults_zero_on_request_error(monkeypatch):
    worker = _make_worker()
    monkeypatch.setattr(
        worker_mod,
        "_open_validated_hf_response",
        MagicMock(side_effect=worker_mod.requests.RequestException("x")),
    )
    assert worker._probe_gguf_file_size("r", "main", "f.gguf", "") == 0
