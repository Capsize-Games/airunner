"""Service-owned download job coordination for headless clients."""

from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
import zipfile
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

try:
    import nltk
except ImportError:
    nltk = None

from airunner_common.settings import AIRUNNER_BASE_PATH, MODELS_DIR
from airunner_services.config.local_settings_store import get_setting
from airunner_services.downloads.civitai import (
    fetch_model_info_for_url,
    get_files_to_download,
    sanitize_filename,
    select_version,
)
from airunner_services.downloads.huggingface import (
    HuggingFaceDownloadRequest,
    prepare_huggingface_download_request,
)
from airunner_common.contract_enums import SignalCode as WorkerSignalCode
from airunner_services.downloads.huggingface_download_worker import (
    HuggingFaceDownloadWorker as ServiceHuggingFaceDownloadWorker,
)
from airunner_services.downloads.service import (
    download_civitai_file,
    require_provider_allowed,
)
from airunner_services.llm.utils.model_downloader import (
    DownloadCancelledError,
    HuggingFaceDownloader as SimpleHuggingFaceDownloader,
)
from airunner_services.utils.job_tracker import JobState, JobStatus, JobTracker
from airunner_services.utils.zip_utils import safe_extract_zip
from airunner_services.runtimes.file_policy import (
    PathPolicyError,
    normalize_local_path,
)
from airunner_services.url_safety import validate_url_for_fetch


class DownloadJobStartsMixin:
    """Start endpoints for download jobs."""

    async def start_huggingface_download(
        self,
        repo_id: str,
        *,
        model_type: str = "llm",
        output_dir: str | None = None,
        missing_files: list[str] | None = None,
        gguf_filename: str | None = None,
        prefer_pre_quantized: bool = True,
    ) -> str:
        """Create and start one HuggingFace download job."""
        require_provider_allowed("huggingface")
        request = prepare_huggingface_download_request(
            repo_id=repo_id,
            model_type=model_type,
            output_dir=output_dir,
            missing_files=missing_files,
            gguf_filename=gguf_filename,
            prefer_pre_quantized=prefer_pre_quantized,
        )
        resolved_output_dir = request.output_dir or _default_hf_output_dir(
            request.repo_id,
            request.model_type,
        )
        normalized_request = replace(
            request,
            output_dir=normalize_local_path(
                resolved_output_dir,
                label="Download output directory",
            ),
        )
        metadata = {
            "provider": "huggingface",
            "repo_id": normalized_request.repo_id,
            "model_type": normalized_request.model_type,
        }
        return await self._start_job(
            metadata,
            self._run_huggingface_job,
            normalized_request,
        )

    async def start_huggingface_file_download(
        self,
        repo_id: str,
        filename: str,
        *,
        output_dir: str,
    ) -> str:
        """Create and start one single-file HuggingFace download job."""
        require_provider_allowed("huggingface")
        safe_name = _safe_filename(filename)
        normalized_output_dir = normalize_local_path(
            output_dir,
            label="Download output directory",
        )
        metadata = {
            "provider": "huggingface",
            "repo_id": repo_id,
            "filename": safe_name,
        }
        return await self._start_job(
            metadata,
            self._run_huggingface_file_job,
            repo_id,
            safe_name,
            normalized_output_dir,
        )

    async def start_civitai_model_download(
        self,
        url: str,
        *,
        output_dir: str | None = None,
        api_key: str | None = None,
    ) -> str:
        """Create and start one CivitAI model download job."""
        require_provider_allowed("civitai")
        resolved_output_dir = normalize_local_path(
            output_dir or os.path.join(MODELS_DIR, "art/models/civitai"),
            label="Download output directory",
        )
        metadata = {"provider": "civitai", "url": url}
        return await self._start_job(
            metadata,
            self._run_civitai_model_job,
            url,
            resolved_output_dir,
            api_key or get_setting("civitai/api_key", ""),
        )

    async def start_civitai_file_download(
        self,
        url: str,
        *,
        output_path: str,
        file_size: int,
        api_key: str | None = None,
    ) -> str:
        """Create and start one CivitAI single-file download job.

        The output file path is constrained to the approved download roots so
        the endpoint cannot be used for arbitrary file writes (GitHub issue
        #2029).
        """
        require_provider_allowed("civitai")
        normalized_output_path = _resolve_safe_file_path(output_path)
        metadata = {"provider": "civitai", "url": url}
        return await self._start_job(
            metadata,
            self._run_civitai_file_job,
            url,
            normalized_output_path,
            max(0, int(file_size)),
            api_key or get_setting("civitai/api_key", ""),
        )

    async def start_url_download(
        self,
        url: str,
        *,
        output_dir: str,
        filename: str | None = None,
        extract_zip: bool = False,
    ) -> str:
        """Create and start one generic URL download job.

        The URL is validated against the SSRF policy and both the output
        directory and filename are constrained to safe local paths before a
        job is queued.
        """
        validate_url_for_fetch(url)
        resolved_output_dir = _resolve_safe_output_dir(output_dir)
        resolved_filename = _safe_filename(filename or _download_filename(url))
        metadata = {"provider": "url", "url": url}
        return await self._start_job(
            metadata,
            self._run_url_download_job,
            url,
            str(resolved_output_dir),
            resolved_filename,
            extract_zip,
        )

    async def start_nltk_download(self, data_names: list[str]) -> str:
        """Create and start one NLTK data download job."""
        resolved_names = [
            name.strip() for name in data_names if str(name).strip()
        ]
        if not resolved_names:
            raise ValueError("At least one NLTK data name is required")
        metadata = {
            "provider": "nltk",
            "data_names": resolved_names,
        }
        return await self._start_job(
            metadata,
            self._run_nltk_download_job,
            resolved_names,
        )

    async def get_status(self, job_id: str) -> JobState | None:
        """Return the tracked state for one download job."""
        return await self._tracker.get_status(job_id)

    async def get_result(
        self,
        job_id: str,
        timeout: float = 300.0,
    ) -> Any:
        """Return the terminal result for one download job."""
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            job = await self._tracker.get_status(job_id)
            if job is None:
                raise ValueError(f"Job {job_id} not found")
            if job.status is JobStatus.COMPLETED:
                return job.result
            if job.status is JobStatus.FAILED:
                raise Exception(job.error or "Job failed")
            if job.status is JobStatus.CANCELLED:
                raise Exception("Job cancelled")
            if asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError(f"Job {job_id} timed out")
            await asyncio.sleep(0.05)

    async def cancel(self, job_id: str) -> bool:
        """Request cancellation for one running download job."""
        with self._lock:
            cancel_event = self._cancel_events.get(job_id)
        if cancel_event is not None:
            cancel_event.set()
        return await self._tracker.cancel_job(job_id)

    def start_huggingface_download_sync(self, *args: Any, **kwargs: Any) -> str:
        """Synchronously create one HuggingFace download job."""
        return asyncio.run(self.start_huggingface_download(*args, **kwargs))

    def start_huggingface_file_download_sync(
        self,
        *args: Any,
        **kwargs: Any,
    ) -> str:
        """Synchronously create one single-file HuggingFace download job."""
        return asyncio.run(self.start_huggingface_file_download(*args, **kwargs))

    def start_civitai_file_download_sync(
        self,
        *args: Any,
        **kwargs: Any,
    ) -> str:
        """Synchronously create one single-file CivitAI download job."""
        return asyncio.run(self.start_civitai_file_download(*args, **kwargs))

    def start_url_download_sync(self, *args: Any, **kwargs: Any) -> str:
        """Synchronously create one generic URL download job."""
        return asyncio.run(self.start_url_download(*args, **kwargs))

    def start_nltk_download_sync(self, *args: Any, **kwargs: Any) -> str:
        """Synchronously create one NLTK data download job."""
        return asyncio.run(self.start_nltk_download(*args, **kwargs))

    def get_status_sync(self, job_id: str) -> JobState | None:
        """Synchronously return the status for one tracked job."""
        return asyncio.run(self.get_status(job_id))

    def cancel_sync(self, job_id: str) -> bool:
        """Synchronously cancel one tracked job."""
        return asyncio.run(self.cancel(job_id))

    async def _start_job(
        self,
        metadata: dict[str, Any],
        runner: Callable[..., None],
        *args: Any,
    ) -> str:
        """Create one tracked job and start its background runner."""
        job_id = await self._tracker.create_job(metadata=metadata)
        cancel_event = threading.Event()
        thread = threading.Thread(
            target=runner,
            args=(job_id, cancel_event, *args),
            daemon=True,
        )
        with self._lock:
            self._cancel_events[job_id] = cancel_event
            self._threads[job_id] = thread
        thread.start()
        return job_id


class DownloadCivitaiMixin:
    """Civitai download orchestration."""

    def _run_civitai_model_job(
        self,
        job_id: str,
        cancel_event: threading.Event,
        url: str,
        output_dir: str,
        api_key: str,
    ) -> None:
        """Run one CivitAI model download inside a background thread."""
        self._update_job(job_id, 0.0, JobStatus.RUNNING)
        try:
            model_name, model_path, files_to_download = (
                self._resolve_civitai_model(url, output_dir, api_key)
            )
            total_size = sum(
                max(0, int(file_info.get("size") or 0))
                for file_info in files_to_download
            )
            downloaded_paths = self._download_civitai_files(
                job_id,
                cancel_event,
                files_to_download,
                model_path,
                total_size,
                api_key,
            )
            if downloaded_paths is None:
                return
            if not files_to_download:
                downloaded_paths.append(str(model_path))
            self._complete_civitai_job(
                job_id, url, model_name, downloaded_paths
            )
        except Exception as exc:
            self._fail_job(job_id, str(exc))
        finally:
            self._forget_job(job_id)

    def _resolve_civitai_model(self, url, output_dir, api_key):
        """Fetch model info and resolve the file download plan."""
        model_info = fetch_model_info_for_url(url, api_key)
        version = model_info.get("selectedVersion") or select_version(
            model_info
        )
        if version is None:
            raise ValueError("No CivitAI model version available")
        model_name = sanitize_filename(
            str(model_info.get("name") or "civitai_model")
        )
        model_path = Path(output_dir) / model_name
        files_to_download = get_files_to_download(version, model_path)
        return model_name, model_path, files_to_download

    def _download_civitai_files(
        self,
        job_id,
        cancel_event,
        files_to_download,
        model_path,
        total_size,
        api_key,
    ):
        """Download each planned file, or None (with cancel) when aborted."""
        downloaded_size = 0
        downloaded_paths = []
        for file_info in files_to_download:
            file_total = max(0, int(file_info.get("size") or 0))
            safe_name = _safe_filename(
                str(file_info.get("filename") or "")
            )
            output_path = _assert_output_path_contained(
                model_path / safe_name
            )
            progress = _civitai_progress_reporter(
                job_id,
                self._tracker,
                downloaded_size,
                total_size,
            )
            completed = download_civitai_file(
                file_info["url"],
                output_path,
                file_total,
                api_key=api_key,
                progress_callback=progress,
                cancel_callback=cancel_event.is_set,
            )
            if not completed or cancel_event.is_set():
                self._cancel_job(job_id)
                return None
            downloaded_size += file_total
            downloaded_paths.append(str(output_path))
        return downloaded_paths

    def _complete_civitai_job(
        self, job_id, url, model_name, downloaded_paths
    ) -> None:
        """Mark a CivitAI model job complete with its result payload."""
        self._complete_job(
            job_id,
            {
                "provider": "civitai",
                "url": url,
                "model_name": model_name,
                "paths": downloaded_paths,
            },
        )

    def _run_civitai_file_job(
        self,
        job_id: str,
        cancel_event: threading.Event,
        url: str,
        output_path: str,
        file_size: int,
        api_key: str,
    ) -> None:
        """Run one CivitAI file download inside a background thread.

        The output file path is re-validated inside the worker thread as
        defense in depth; a job that fails validation is failed instead of
        writing any file.
        """
        self._update_job(job_id, 0.0, JobStatus.RUNNING)
        progress = _civitai_progress_reporter(
            job_id,
            self._tracker,
            0,
            file_size,
        )
        try:
            output_path = _resolve_safe_file_path(output_path)
            completed = download_civitai_file(
                url,
                output_path,
                file_size,
                api_key=api_key,
                progress_callback=progress,
                cancel_callback=cancel_event.is_set,
            )
            if not completed or cancel_event.is_set():
                self._cancel_job(job_id)
                return
            self._complete_job(
                job_id,
                {
                    "provider": "civitai",
                    "url": url,
                    "paths": [output_path],
                },
            )
        except Exception as exc:
            self._fail_job(job_id, str(exc))
        finally:
            self._forget_job(job_id)


class DownloadJobService(DownloadJobStartsMixin, DownloadCivitaiMixin):
    """Coordinate provider downloads behind one shared job lifecycle."""

    def __init__(
        self,
        tracker: JobTracker | None = None,
        huggingface_downloader: SimpleHuggingFaceDownloader | None = None,
        huggingface_worker_factory: (
            Callable[[], ServiceHuggingFaceDownloadWorker] | None
        ) = None,
    ) -> None:
        self._tracker = tracker or JobTracker()
        self._huggingface_downloader = (
            huggingface_downloader or SimpleHuggingFaceDownloader()
        )
        self._huggingface_worker_factory = (
            huggingface_worker_factory or ServiceHuggingFaceDownloadWorker
        )
        self._cancel_events: dict[str, threading.Event] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._lock = threading.Lock()

    def _run_huggingface_job(
        self,
        job_id: str,
        cancel_event: threading.Event,
        request: HuggingFaceDownloadRequest,
    ) -> None:
        """Run one HuggingFace download inside a background thread."""
        self._update_job(job_id, 0.0, JobStatus.RUNNING)
        worker = self._huggingface_worker_factory()

        handle_signal, outcome = self._make_huggingface_signal_handler(
            job_id
        )
        stop_watch = threading.Event()

        def watch_cancel() -> None:
            """Propagate job cancellation into the download worker."""
            while not stop_watch.is_set():
                if cancel_event.is_set():
                    worker.is_cancelled = True
                    return
                time.sleep(0.05)

        worker.emit_signal = handle_signal  # type: ignore[method-assign]
        cancel_watcher = threading.Thread(target=watch_cancel, daemon=True)
        cancel_watcher.start()
        try:
            worker.handle_message(request.as_payload())
            if cancel_event.is_set() or worker.is_cancelled:
                self._cancel_job(job_id)
                return
            if outcome["failure"] is not None:
                self._fail_job(job_id, outcome["failure"])
                return
            self._complete_huggingface_result(
                job_id, request, outcome["completion"]
            )
        except Exception as exc:
            self._fail_job(job_id, str(exc))
        finally:
            stop_watch.set()
            cancel_watcher.join(timeout=0.1)
            self._forget_job(job_id)

    def _run_huggingface_file_job(
        self,
        job_id: str,
        cancel_event: threading.Event,
        repo_id: str,
        filename: str,
        output_dir: str,
    ) -> None:
        """Run one single-file HuggingFace download inside a background thread.

        The filename is re-validated inside the worker thread as defense
        in depth; a job that fails validation is failed instead of
        writing any file.
        """
        try:
            filename = _safe_filename(filename)
        except (ValueError, PathPolicyError) as exc:
            self._fail_job(job_id, str(exc))
            self._forget_job(job_id)
            return
        self._update_job(job_id, 0.0, JobStatus.RUNNING)
        self._record_log_message(job_id, f"Starting download: {filename}")
        progress = self._make_huggingface_progress_reporter(job_id, filename)

        try:
            path = self._huggingface_downloader.download_file(
                repo_id,
                filename,
                output_dir,
                progress_callback=progress,
                cancel_callback=cancel_event.is_set,
            )
            self._complete_huggingface_job(job_id, repo_id, filename, path)
        except DownloadCancelledError:
            self._cancel_job(job_id)
        except Exception as exc:
            self._fail_job(job_id, str(exc))
        finally:
            self._forget_job(job_id)

    def _make_huggingface_progress_reporter(self, job_id: str, filename: str):
        """Build the throttled progress callback for a Hugging Face file job."""
        last_progress = -1.0

        def progress(downloaded: int, total: int) -> None:
            """Report throttled progress for one Hugging Face file job."""
            nonlocal last_progress
            current_progress = _coerce_progress(downloaded, total)
            if current_progress < 100.0 and current_progress - last_progress < 1.0:
                return
            last_progress = current_progress
            asyncio.run(
                self._tracker.update_progress(
                    job_id,
                    current_progress,
                    JobStatus.RUNNING,
                )
            )
            self._record_file_progress(
                job_id,
                filename,
                downloaded,
                total,
            )

        return progress

    def _make_huggingface_signal_handler(self, job_id: str):
        """Build the signal handler folding worker events into outcomes."""
        outcome: dict[str, Any] = {"completion": None, "failure": None}

        def handle_signal(code: object, data: dict[str, Any] | None = None) -> None:
            """Fold one worker signal into job progress or completion."""
            payload = data or {}
            if code == WorkerSignalCode.UPDATE_DOWNLOAD_LOG:
                self._record_log_message(job_id, str(payload.get("message") or ""))
                return
            if code == WorkerSignalCode.UPDATE_DOWNLOAD_PROGRESS:
                progress = float(payload.get("progress") or 0.0)
                self._update_job(job_id, progress, JobStatus.RUNNING)
                return
            if code == WorkerSignalCode.UPDATE_FILE_DOWNLOAD_PROGRESS:
                self._record_file_progress(
                    job_id,
                    str(payload.get("filename") or ""),
                    int(payload.get("downloaded") or 0),
                    int(payload.get("total") or 0),
                )
                return
            if code == WorkerSignalCode.HUGGINGFACE_DOWNLOAD_COMPLETE:
                outcome["completion"] = payload
                return
            if code == WorkerSignalCode.HUGGINGFACE_DOWNLOAD_FAILED:
                outcome["failure"] = str(payload.get("error") or "Download failed")

        return handle_signal, outcome

    def _complete_huggingface_result(
        self, job_id: str, request, completion
    ) -> None:
        """Complete or fail one HuggingFace job from its worker signals."""
        if completion is None:
            self._fail_job(
                job_id,
                "Download ended without completion signal",
            )
            return
        model_path = str(completion.get("model_path") or request.output_dir or "")
        self._complete_job(
            job_id,
            {
                "provider": "huggingface",
                "repo_id": str(
                    completion.get("repo_id") or request.repo_id
                ),
                "model_type": str(
                    completion.get("model_type") or request.model_type
                ),
                "paths": [model_path] if model_path else [],
                "pipeline_action": completion.get("pipeline_action"),
            },
        )

    def _complete_huggingface_job(
        self, job_id: str, repo_id: str, filename: str, path
    ) -> None:
        """Mark a Hugging Face file job complete with its result payload."""
        self._complete_job(
            job_id,
            {
                "provider": "huggingface",
                "repo_id": repo_id,
                "filename": filename,
                "paths": [str(path)],
            },
        )

    def _run_url_download_job(
        self,
        job_id: str,
        cancel_event: threading.Event,
        url: str,
        output_dir: str,
        filename: str,
        extract_zip: bool,
    ) -> None:
        """Run one generic URL download, optionally extracting a ZIP.

        The URL, output directory, and filename are re-validated inside the
        worker thread as defense in depth; a job that fails validation is
        failed instead of writing any file.
        """
        self._update_job(job_id, 0.0, JobStatus.RUNNING)
        target = self._validate_url_job_target(
            job_id, url, output_dir, filename
        )
        if target is None:
            return
        output_root, output_path, filename = target
        self._record_log_message(job_id, f"Starting download: {filename}")
        progress = self._make_url_progress_reporter(job_id, filename)

        try:
            completed = download_civitai_file(
                url,
                output_path,
                0,
                progress_callback=progress,
                cancel_callback=cancel_event.is_set,
            )
            if not completed or cancel_event.is_set():
                self._cancel_job(job_id)
                return
            paths = self._finalize_download_output(
                job_id,
                output_root,
                output_path,
                output_dir,
                filename,
                extract_zip,
            )
            self._complete_job(
                job_id,
                {
                    "provider": "url",
                    "url": url,
                    "paths": paths,
                },
            )
        except Exception as exc:
            self._fail_job(job_id, str(exc))
        finally:
            self._forget_job(job_id)

    def _validate_url_job_target(self, job_id, url, output_dir, filename):
        """Re-validate URL, directory, and filename for one URL job.

        Returns:
            The (output_root, output_path, filename) triple, or None
            (after failing the job) when validation rejects the job.
        """
        try:
            validate_url_for_fetch(url)
            output_root = _resolve_safe_output_dir(output_dir)
            safe_filename = _safe_filename(filename)
        except (ValueError, PathPolicyError) as exc:
            self._fail_job(job_id, str(exc))
            self._forget_job(job_id)
            return None
        output_root.mkdir(parents=True, exist_ok=True)
        output_path = output_root / safe_filename
        try:
            _assert_output_path_contained(output_path)
        except PathPolicyError as exc:
            self._fail_job(job_id, str(exc))
            self._forget_job(job_id)
            return None
        return output_root, output_path, safe_filename

    def _make_url_progress_reporter(self, job_id, filename):
        """Build the throttled progress callback for one URL download job."""
        last_progress = -1.0

        def progress(downloaded: int, total: int) -> None:
            """Report throttled progress for one URL download job."""
            nonlocal last_progress
            current_progress = _coerce_progress(downloaded, total)
            if current_progress < 100.0 and current_progress - last_progress < 1.0:
                return
            last_progress = current_progress
            self._update_job(job_id, current_progress, JobStatus.RUNNING)
            self._record_file_progress(
                job_id,
                filename,
                downloaded,
                total,
            )

        return progress

    def _finalize_download_output(
        self, job_id, output_root, output_path, output_dir, filename, extract_zip
    ):
        """Extract the archive when requested and return result paths."""
        if extract_zip:
            self._record_log_message(job_id, f"Extracting {filename}...")
            with zipfile.ZipFile(output_path, "r") as archive:
                safe_extract_zip(archive, output_root)
            output_path.unlink(missing_ok=True)
            return [output_dir]
        return [str(output_path)]

    def _record_log_message(self, job_id: str, message: str) -> None:
        """Persist one user-facing log message into job metadata."""
        if not message:
            return
        self._update_job_metadata(
            job_id,
            {"last_log_message": message},
        )

    def _record_file_progress(
        self,
        job_id: str,
        filename: str,
        downloaded: int,
        total: int,
    ) -> None:
        """Persist one file-progress update into job metadata."""
        if not filename:
            return
        self._update_job_metadata(
            job_id,
            {
                "file_progress": {
                    "filename": filename,
                    "downloaded": max(0, int(downloaded)),
                    "total": max(0, int(total)),
                }
            },
        )

    def _update_job_metadata(
        self,
        job_id: str,
        metadata: dict[str, Any],
    ) -> None:
        """Push one metadata update into the shared tracker."""
        asyncio.run(self._tracker.update_metadata(job_id, metadata))

    def _run_nltk_download_job(
        self,
        job_id: str,
        cancel_event: threading.Event,
        data_names: list[str],
    ) -> None:
        """Run one NLTK data download job inside a background thread."""
        self._update_job(job_id, 0.0, JobStatus.RUNNING)
        if nltk is None:
            self._fail_job(job_id, "NLTK is not installed")
            self._forget_job(job_id)
            return

        original_limit = sys.getrecursionlimit()
        total = max(1, len(data_names))
        downloaded_names: list[str] = []

        try:
            sys.setrecursionlimit(1500)
            for index, data_name in enumerate(data_names, start=1):
                if cancel_event.is_set():
                    self._cancel_job(job_id)
                    return

                completed = bool(nltk.download(data_name, quiet=True))
                if not completed:
                    raise RuntimeError(
                        f"Failed to download NLTK {data_name}"
                    )

                downloaded_names.append(data_name)
                progress = min(99.0, (float(index) / float(total)) * 100.0)
                self._update_job(job_id, progress, JobStatus.RUNNING)

            if cancel_event.is_set():
                self._cancel_job(job_id)
                return

            self._complete_job(
                job_id,
                {
                    "provider": "nltk",
                    "data_names": downloaded_names,
                },
            )
        except Exception as exc:
            self._fail_job(job_id, str(exc))
        finally:
            sys.setrecursionlimit(original_limit)
            self._forget_job(job_id)

    def _update_job(
        self,
        job_id: str,
        progress: float,
        status: JobStatus,
    ) -> None:
        """Push one status update into the shared tracker."""
        asyncio.run(self._tracker.update_progress(job_id, progress, status))

    def _complete_job(self, job_id: str, result: dict[str, Any]) -> None:
        """Mark one job as complete in the shared tracker."""
        asyncio.run(self._tracker.complete_job(job_id, result))

    def _fail_job(self, job_id: str, error: str) -> None:
        """Mark one job as failed in the shared tracker."""
        asyncio.run(self._tracker.fail_job(job_id, error))

    def _cancel_job(self, job_id: str) -> None:
        """Mark one job as cancelled in the shared tracker."""
        asyncio.run(self._tracker.cancel_job(job_id))

    def _forget_job(self, job_id: str) -> None:
        """Drop one finished thread and cancel token from local state."""
        with self._lock:
            self._cancel_events.pop(job_id, None)
            self._threads.pop(job_id, None)


def _default_hf_output_dir(repo_id: str, model_type: str) -> str:
    """Return the shared local output directory for one HF model type."""
    model_name = repo_id.split("/")[-1]
    if model_type in {"llm", "gguf"}:
        return os.path.join(MODELS_DIR, "text/models/llm/causallm", model_name)
    if model_type == "art":
        return os.path.join(MODELS_DIR, "art/models", model_name)
    if model_type == "tts":
        return os.path.join(MODELS_DIR, "text/models/tts", model_name)
    if model_type == "stt":
        return os.path.join(MODELS_DIR, "text/models/stt", model_name)
    if model_type == "embedding":
        return os.path.join(MODELS_DIR, "text/models/llm/embedding", model_name)
    return os.path.join(MODELS_DIR, "models", model_name)


def _coerce_progress(current: int, total: int) -> float:
    """Return one normalized progress percentage."""
    if total <= 0:
        return 0.0
    return max(0.0, min(99.0, (float(current) / float(total)) * 100.0))


def _download_root() -> Path:
    """Return the allowed root for generic URL downloads."""
    root = os.environ.get("AIRUNNER_DOWNLOAD_ROOT", "").strip() or MODELS_DIR
    return Path(os.path.expanduser(root)).resolve()


def _resolve_safe_output_dir(output_dir: str) -> Path:
    """Return one output directory resolved inside the allowed download root."""
    raw = str(output_dir or "").strip()
    if not raw:
        raise PathPolicyError("Download output directory is required")
    candidate = Path(os.path.expandvars(raw)).expanduser().resolve()
    root = _download_root()
    try:
        candidate.relative_to(root)
    except ValueError:
        raise PathPolicyError(
            f"Download output directory must be inside {root}"
        ) from None
    return candidate


def _resolve_safe_file_path(output_path: str) -> str:
    """Return one resolved output file path constrained to approved roots.

    The path is fully resolved (including any symlinks) and must stay inside
    the configured download root or the shared art-models directory. The
    final component must be a plain basename so a caller cannot redirect a
    download onto an arbitrary file on disk (GitHub issue #2029).
    """
    raw = str(output_path or "").strip()
    if not raw or "\x00" in raw:
        raise PathPolicyError("Download file path is not allowed")
    candidate = Path(os.path.expandvars(raw)).expanduser()
    if not candidate.name or candidate.name in {".", ".."}:
        raise PathPolicyError("Download file path is not allowed")
    resolved = candidate.resolve()
    if not _path_within_any_root(resolved):
        raise PathPolicyError(
            "Download file path must stay inside an approved directory"
        )
    return str(resolved)


def _assert_output_path_contained(path: Path | str) -> Path:
    """Return one realpath-resolved path verified inside an approved root.

    Used as defense in depth before writing so a pre-existing symlink at the
    final output path cannot redirect a download outside the approved roots.
    """
    resolved = Path(path).resolve()
    if not _path_within_any_root(resolved):
        raise PathPolicyError(
            "Download path must stay inside an approved directory"
        )
    return resolved


def _path_within_any_root(path: Path) -> bool:
    """Return whether one resolved path lives inside an approved write root."""
    return any(_path_within_root(path, root) for root in _write_roots())


def _path_within_root(candidate: Path, root: Path) -> bool:
    """Return whether one candidate path is inside one root path."""
    try:
        candidate.relative_to(root)
        return True
    except ValueError:
        return False


def _write_roots() -> list[Path]:
    """Return the approved write roots for download outputs."""
    roots = [_download_root()]
    art_models_root = (
        Path(os.path.expanduser(AIRUNNER_BASE_PATH)) / "art" / "models"
    ).resolve()
    roots.append(art_models_root)
    return roots


def _safe_filename(filename: str) -> str:
    """Return one sanitized basename that cannot escape its output directory."""
    raw = str(filename or "").strip()
    if not raw or "\x00" in raw:
        raise PathPolicyError("Download filename is not allowed")
    base = os.path.basename(raw)
    if not base or base in {".", ".."} or base != raw:
        raise PathPolicyError("Download filename is not allowed")
    if os.sep in base or (os.altsep and os.altsep in base):
        raise PathPolicyError("Download filename is not allowed")
    return base


def _download_filename(url: str) -> str:
    """Return one filesystem filename derived from a URL path."""
    candidate = url.split("?", 1)[0].rstrip("/").split("/")[-1]
    return candidate or "download.bin"


def _progress_reporter(
    job_id: str,
    tracker: JobTracker,
) -> Callable[[str, int, int], None]:
    """Return one throttled HF progress callback."""
    last_progress = -1.0

    def report(_filename: str, downloaded: int, total: int) -> None:
        """Report throttled progress for one Hugging Face download."""
        nonlocal last_progress
        progress = _coerce_progress(downloaded, total)
        if progress < 100.0 and progress - last_progress < 1.0:
            return
        last_progress = progress
        asyncio.run(tracker.update_progress(job_id, progress, JobStatus.RUNNING))

    return report


def _civitai_progress_reporter(
    job_id: str,
    tracker: JobTracker,
    completed_bytes: int,
    total_bytes: int,
) -> Callable[[int, int], None]:
    """Return one throttled CivitAI progress callback."""
    last_progress = -1.0

    def report(downloaded: int, total: int) -> None:
        """Report throttled overall progress for one CivitAI download."""
        nonlocal last_progress
        overall_total = total_bytes or total
        overall_progress = _coerce_progress(completed_bytes + downloaded, overall_total)
        if overall_progress < 100.0 and overall_progress - last_progress < 1.0:
            return
        last_progress = overall_progress
        asyncio.run(
            tracker.update_progress(job_id, overall_progress, JobStatus.RUNNING)
        )

    return report


__all__ = ["DownloadJobService"]