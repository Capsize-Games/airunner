"""OpenVoice ZIP download and extraction mixin.

Extracted from ``huggingface_download_worker`` (issue #2483) so the
ZIP-download responsibility lives in one module. ``HuggingFaceDownloadWorker``
still inherits :class:`HFZipDownloadMixin` from here; this module is
the only definition of the mixin and the original module re-exports it.
"""

from __future__ import annotations

import os
from pathlib import Path

import requests

from airunner_common.contract_enums import SignalCode
from airunner_services.downloads.huggingface import (
    PathPolicyError,
    _contained_hf_path,
    _open_validated_hf_response,
    safe_hf_filename,
)
from airunner_services.utils.zip_utils import safe_extract_zip


class HFZipDownloadMixin:
    """OpenVoice ZIP download and extraction."""

    def _download_and_extract_zip(self, zip_url: str, output_dir: str):
        """Download and extract a ZIP file with progress tracking.

        Args:
            zip_url: Direct URL to the ZIP file
            output_dir: Directory to extract to
        """
        setup = self._setup_zip_download(zip_url, output_dir)
        if setup is None:
            return
        filename, model_path = setup
        file_size = self._fetch_zip_size(zip_url, filename)
        self._download_and_extract_zip_contents(
            zip_url, filename, model_path, file_size
        )

    def _setup_zip_download(self, zip_url: str, output_dir: str):
        """Validate the ZIP URL and stage download state.

        Returns ``(filename, model_path)``, or ``None`` when the URL was
        rejected and the caller must stop.
        """
        try:
            filename = safe_hf_filename(os.path.basename(zip_url))
        except PathPolicyError as exc:
            self.logger.error("Refusing ZIP download: %s", exc)
            self.emit_signal(
                self._failed_signal,
                {"error": str(exc)},
            )
            return None
        model_path = Path(output_dir)
        model_path.mkdir(parents=True, exist_ok=True)

        # Initialize download state
        self.is_cancelled = False
        self._completed_files.clear()
        self._failed_files.clear()
        self._file_progress.clear()
        self._file_sizes.clear()
        self._file_threads.clear()
        self._total_downloaded = 0
        self._total_size = 0

        temp_dir = self._prepare_temp_dir(model_path)

        self._model_path = model_path
        self._temp_dir = temp_dir

        self.emit_signal(
            SignalCode.UPDATE_DOWNLOAD_LOG,
            {"message": f"Starting ZIP download: {filename}"},
        )
        return filename, model_path

    def _fetch_zip_size(self, zip_url: str, filename: str) -> int:
        """Probe the ZIP size with a HEAD request and record it."""
        try:
            with _open_validated_hf_response(
                "head", zip_url, {}, 30
            ) as head_response:
                head_response.raise_for_status()
                file_size = int(head_response.headers.get("Content-Length", 0))
        except (requests.RequestException, ValueError) as e:
            self.logger.error(f"Failed to get ZIP file size: {e}")
            file_size = 0

        self._total_size = file_size
        self._file_sizes[filename] = file_size

        size_mb = file_size / (1024 * 1024)
        self.emit_signal(
            SignalCode.UPDATE_DOWNLOAD_LOG,
            {"message": f"Downloading: {filename} ({size_mb:.1f} MB)"},
        )
        return file_size

    def _download_and_extract_zip_contents(
        self, zip_url: str, filename: str, model_path: Path, file_size: int
    ):
        """Download the ZIP bytes, extract them, and signal completion."""
        import zipfile

        # Download the file
        temp_path = _contained_hf_path(self._temp_dir, filename)
        try:
            with _open_validated_hf_response(
                "get", zip_url, {}, 300
            ) as response:
                response.raise_for_status()

                downloaded = 0
                with open(temp_path, "wb") as f:
                    for chunk in response.iter_content(chunk_size=8192):
                        if self.is_cancelled:
                            self.emit_signal(
                                self._failed_signal,
                                {"error": "Download cancelled"},
                            )
                            return

                        if chunk:
                            f.write(chunk)
                            downloaded += len(chunk)

                            # Update progress every ~1MB
                            if downloaded % (1024 * 1024) < 8192:
                                self._update_file_progress(
                                    filename, downloaded, file_size
                                )

                self._update_file_progress(filename, downloaded, file_size)

            self.emit_signal(
                SignalCode.UPDATE_DOWNLOAD_LOG,
                {"message": f"Extracting {filename}..."},
            )

            # Extract the ZIP
            with zipfile.ZipFile(temp_path, "r") as zip_ref:
                safe_extract_zip(zip_ref, model_path)

            # Clean up
            temp_path.unlink()
            self._cleanup_temp_files()

            self.emit_signal(
                SignalCode.UPDATE_DOWNLOAD_LOG,
                {"message": f"Successfully extracted {filename}"},
            )

            self.emit_signal(
                self._complete_signal,
                {"model_path": str(model_path), "model_type": "openvoice_zip"},
            )

        except Exception as e:
            self.logger.error(f"Failed to download/extract ZIP: {e}")
            self.emit_signal(
                self._failed_signal,
                {"error": str(e)},
            )
