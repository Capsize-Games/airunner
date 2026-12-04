"""Pin the HFZipDownloadMixin split (issue #2483).

The ZIP-download mixin moved from ``huggingface_download_worker`` to
``hf_zip_download_mixin`` (with the validated-response/path/revision
helpers moving to ``downloads.huggingface``). These tests lock the
contract the split must preserve: class identity, the import surface,
MRO wiring, and the moved methods' observable behavior.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import airunner_services.downloads.huggingface_download_worker as worker_module
from airunner_services.downloads.huggingface_download_worker import (
    HFZipDownloadMixin,
    HuggingFaceDownloadWorker,
)
from airunner_services.downloads.hf_zip_download_mixin import (
    HFZipDownloadMixin as MixinFromNewModule,
)
from airunner_services.downloads import huggingface as hf_module


def test_mixin_identity_and_reexport() -> None:
    """One class object, reachable from both the old and new module."""
    assert HFZipDownloadMixin is MixinFromNewModule
    assert worker_module.HFZipDownloadMixin is MixinFromNewModule


def test_worker_mro_still_includes_mixin() -> None:
    """HuggingFaceDownloadWorker composition is unchanged by the move."""
    assert HFZipDownloadMixin in HuggingFaceDownloadWorker.__mro__


def test_shared_helpers_live_in_downloads_huggingface() -> None:
    """Moved validators are importable from their new home."""
    assert callable(hf_module._open_validated_hf_response)
    assert callable(hf_module._contained_hf_path)
    assert callable(hf_module._safe_hf_revision)
    assert hf_module._safe_hf_revision("main") == "main"
    with pytest.raises(ValueError):
        hf_module._safe_hf_revision("../escape")


@pytest.fixture
def zip_worker(tmp_path: Path) -> SimpleNamespace:
    """Bare mixin host with stubbed worker state and signals."""
    host = SimpleNamespace()
    host.logger = Mock()
    host.emit_signal = Mock()
    host._failed_signal = "failed"
    host._complete_signal = "complete"
    host.is_cancelled = False
    host._completed_files = set()
    host._failed_files = set()
    host._file_progress = {}
    host._file_sizes = {}
    host._file_threads = {}
    host._total_downloaded = 0
    host._total_size = 0
    host._tmp = tmp_path
    host._temp_dir = tmp_path
    host._prepare_temp_dir = Mock(return_value=tmp_path)
    host._update_file_progress = Mock()
    host._cleanup_temp_files = Mock()
    return host


def test_setup_rejects_unsafe_filename(zip_worker: SimpleNamespace) -> None:
    """A path-escaping ZIP URL is refused and the caller must stop."""
    bound_setup = HFZipDownloadMixin._setup_zip_download.__get__(zip_worker)
    # basename keeps the backslash on POSIX, so safe_hf_filename rejects it.
    assert bound_setup("https://cdn/x/..\\evil.zip", "/tmp/o") is None
    zip_worker.emit_signal.assert_called_once()
    assert zip_worker.emit_signal.call_args[0][0] == "failed"


def test_fetch_zip_size_failure_records_zero_and_logs(
    zip_worker: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A HEAD failure records size 0 and logs instead of raising."""
    import requests as _requests
    import airunner_services.downloads.hf_zip_download_mixin as mixin_module

    def _boom(*args: object, **kwargs: object) -> object:
        raise _requests.RequestException("network down")

    monkeypatch.setattr(mixin_module, "_open_validated_hf_response", _boom)
    bound_fetch = HFZipDownloadMixin._fetch_zip_size.__get__(zip_worker)
    assert bound_fetch("https://cdn/x/model.zip", "model.zip") == 0
    assert zip_worker._file_sizes["model.zip"] == 0
    zip_worker.logger.error.assert_called_once()


def test_cancelled_download_signals_failure(
    zip_worker: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A cancelled ZIP download signals failure without extracting."""
    import airunner_services.downloads.hf_zip_download_mixin as mixin_module
    import zipfile as _zipfile

    archive = tmp_path / "model.zip"
    with _zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("a.txt", "x")

    class _Resp:
        headers: dict = {}

        def raise_for_status(self) -> None:
            return None

        def iter_content(self, chunk_size: int = 8192):  # noqa: ANN001
            zip_worker.is_cancelled = True
            yield b"bytes"

        def __enter__(self) -> "_Resp":
            return self

        def __exit__(self, *args: object) -> bool:
            return False

    monkeypatch.setattr(
        mixin_module, "_open_validated_hf_response", lambda *a, **k: _Resp()
    )
    _contents = HFZipDownloadMixin._download_and_extract_zip_contents
    bound_contents = _contents.__get__(
        zip_worker
    )
    bound_contents("https://cdn/x/model.zip", "model.zip", tmp_path, 5)
    failures = [
        c for c in zip_worker.emit_signal.call_args_list if c[0][0] == "failed"
    ]
    assert failures
    assert failures[0][0][1] == {"error": "Download cancelled"}
