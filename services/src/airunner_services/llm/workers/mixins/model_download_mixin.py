"""Service-owned model download operations for the LLM worker."""

import os
import time
import threading
from typing import Dict, Optional

from airunner_common.contract_enums import ModelStatus, ModelType
from airunner_common.llm_response import LLMResponse
from airunner_services.llm.provider_config import LLMProviderConfig
from airunner_services.utils.application.enum_resolver import signal_code_proxy


SignalCode = signal_code_proxy(
    {
        "HUGGINGFACE_DOWNLOAD_COMPLETE": "huggingface_download_complete",
        "HUGGINGFACE_DOWNLOAD_FAILED": "huggingface_download_failed",
        "LLM_CONVERT_TO_GGUF_SIGNAL": "llm_convert_to_gguf_signal",
        "LLM_TEXT_STREAMED_SIGNAL": "llm_text_streamed_signal",
        "UPDATE_DOWNLOAD_LOG": "update_download_log",
        "UPDATE_DOWNLOAD_PROGRESS": "update_download_progress",
        "UPDATE_FILE_DOWNLOAD_PROGRESS": "update_file_download_progress",
    }
)


class HeadlessDownloadProgress:
    """Track one headless model download with tqdm when available."""

    def __init__(self, model_name: str, model_path: str):
        """Initialize headless download progress state."""
        self.model_name = model_name
        self.model_path = model_path
        self._overall_bar = None
        self._file_bars: Dict[str, object] = {}
        self._lock = threading.Lock()
        self._completed = threading.Event()
        self._failed = False
        self._error_message = ""

        try:
            from tqdm import tqdm

            self._tqdm = tqdm
        except ImportError:
            self._tqdm = None
            print("[Download] tqdm not installed, using simple output")  # intentional CLI output

    def on_log_updated(self, data: Dict) -> None:
        """Handle one download log message."""
        message = data.get("message", "")
        if self._tqdm:
            self._tqdm.write(f"[Download] {message}")
        else:
            print(f"[Download] {message}")  # intentional CLI output

    def on_progress_updated(self, data: Dict) -> None:
        """Handle one overall download progress update."""
        progress = data.get("progress", 0)

        if self._tqdm and self._overall_bar is None:
            self._overall_bar = self._tqdm(
                total=100,
                desc=f"Downloading {self.model_name}",
                unit="%",
                position=0,
                leave=True,
            )

        if self._overall_bar:
            self._overall_bar.n = progress
            self._overall_bar.refresh()
        elif not self._tqdm:
            print(  # intentional CLI output
                f"\r[Download] Overall progress: {progress:.1f}%",
                end="",
                flush=True,
            )

        if progress >= 100:
            if self._tqdm:
                self._tqdm.write(f"Download complete: {self.model_name}")
            else:
                print(f"\n[Download] Complete: {self.model_name}")  # intentional CLI output

        self._completed.set()

    def on_download_complete(self, data: Dict) -> None:
        """Mark one headless download as complete."""
        with self._lock:
            for bar in self._file_bars.values():
                bar.close()
            self._file_bars.clear()

            if self._overall_bar:
                self._overall_bar.close()
                self._overall_bar = None

        if self._tqdm:
            self._tqdm.write(f"Download complete: {self.model_name}")
        else:
            print(f"\n[Download] Complete: {self.model_name}")  # intentional CLI output

        self._completed.set()

    def on_download_failed(self, data: Dict) -> None:
        """Mark one headless download as failed."""
        error = data.get("error", "Unknown error")
        self._failed = True
        self._error_message = error

        with self._lock:
            for bar in self._file_bars.values():
                bar.close()
            self._file_bars.clear()

            if self._overall_bar:
                self._overall_bar.close()
                self._overall_bar = None

        if self._tqdm:
            self._tqdm.write(f"Download failed: {error}")
        else:
            print(f"\n[Download] Failed: {error}")  # intentional CLI output

        self._completed.set()

    def wait_for_completion(self, timeout: float = 3600) -> bool:
        """Wait for download completion and report success."""
        completed = self._completed.wait(timeout=timeout)
        return completed and not self._failed

    @property
    def error_message(self) -> str:
        """Return the last download error message."""
        return self._error_message


class ModelDownloadMixin:
    """Handle LLM model download requests for GUI and headless flows."""

    def _resolve_download_context(self, data: Dict, model_type):
        """Resolve the download target, upgrading to GGUF when resolved."""
        model_path = data.get("model_path", "")
        model_name = data.get("model_name", "Unknown Model")
        repo_id = data.get("repo_id", "")
        gguf_filename = data.get("gguf_filename")
        convert_to_gguf = data.get("convert_to_gguf", False)

        resolved_download = LLMProviderConfig.resolve_download_target(
            "local",
            repo_id=repo_id,
            prefer_pre_quantized=True,
        )
        if resolved_download and resolved_download.get("model_type") == "gguf":
            if (
                repo_id != resolved_download["repo_id"]
                or model_type != "gguf"
                or gguf_filename != resolved_download["gguf_filename"]
            ):
                self.logger.info(
                    "Upgrading LLM download request from %s to GGUF artifact "
                    "%s/%s",
                    repo_id,
                    resolved_download["repo_id"],
                    resolved_download["gguf_filename"],
                )
            repo_id = resolved_download["repo_id"]
            model_type = "gguf"
            gguf_filename = resolved_download["gguf_filename"]
            model_name = resolved_download.get("model_name", model_name)

        self._pending_convert_to_gguf = convert_to_gguf

        self.logger.info(
            "Model download required: %s at %s (GGUF: %s, convert_after: %s)",
            model_name,
            model_path,
            model_type == "gguf" or gguf_filename is not None,
            convert_to_gguf,
        )
        return (
            model_type,
            model_name,
            repo_id,
            gguf_filename,
            convert_to_gguf,
        )

    def on_llm_model_download_required_signal(self, data: Dict) -> None:
        """Start a model download through the headless or GUI flow."""
        model_type = data.get("model_type", "llm")
        if model_type == "embedding":
            self.logger.debug(
                "Ignoring embedding model download request - "
                "handled by RAG system"
            )
            return

        if self._download_dialog_showing:
            self.logger.debug(
                "Download dialog already showing, ignoring duplicate signal"
            )
            return

        model_path = data.get("model_path", "")
        (
            model_type,
            model_name,
            repo_id,
            gguf_filename,
            convert_to_gguf,
        ) = self._resolve_download_context(data, model_type)

        is_gguf = model_type == "gguf" or gguf_filename is not None

        if not repo_id:
            self.logger.error("No repo_id provided in download request")
            return

        model_info = self._get_model_info(repo_id)
        if not model_info:
            return

        if is_gguf:
            model_info = dict(model_info)
            model_info["is_gguf"] = True
            model_info["gguf_filename"] = gguf_filename

        self._dispatch_model_download(
            model_info,
            model_path,
            repo_id,
            data.get("missing_files"),
        )

    def _dispatch_model_download(
        self,
        model_info,
        model_path,
        repo_id,
        missing_files,
    ) -> None:
        """Route one resolved download to the GUI or headless flow."""
        if self._has_download_ui_delegate():
            if self._request_gui_download(
                model_info,
                model_path,
                repo_id,
                missing_files,
            ):
                return
            self.logger.error("Unable to show GUI download dialog")
            return

        # Run the headless download off-thread. The download-required signal
        # can be emitted synchronously during request handling; completion is
        # queued back to the LLM worker so model loading and retries stay
        # serialized with ordinary generation.
        self._download_dialog_showing = True
        threading.Thread(
            target=self._download_headless,
            args=(
                model_info,
                model_path,
                repo_id,
                missing_files,
            ),
            daemon=True,
            name="llm-headless-download",
        ).start()

    def _has_download_ui_delegate(self) -> bool:
        """Return whether one GUI delegate is available for downloads."""
        delegate = getattr(self, "download_ui_delegate", None)
        return callable(getattr(delegate, "show_llm_download_dialog", None))

    def _request_gui_download(
        self,
        model_info: Dict,
        model_path: str,
        repo_id: str,
        missing_files: Optional[list] = None,
    ) -> bool:
        """Ask one GUI delegate to present the download dialog."""
        delegate = getattr(self, "download_ui_delegate", None)
        show_dialog = getattr(delegate, "show_llm_download_dialog", None)
        if not callable(show_dialog):
            return False
        self._download_dialog_showing = True
        try:
            shown = bool(
                show_dialog(
                    self,
                    model_info,
                    model_path,
                    repo_id,
                    missing_files,
                )
            )
        except Exception as exc:
            self._download_dialog_showing = False
            self.logger.error("Error showing GUI download dialog: %s", exc)
            return False
        if not shown:
            self._download_dialog_showing = False
        return shown

    def _download_headless(
        self,
        model_info: Dict,
        model_path: str,
        repo_id: str,
        missing_files: Optional[list] = None,
    ) -> bool:
        """Download one model in headless mode with progress output."""
        (
            progress,
            job_service,
            download_model_type,
            output_dir,
            is_gguf,
            gguf_filename,
        ) = self._prepare_headless_download(model_info, model_path, repo_id)

        try:
            progress.on_log_updated(
                {"message": f"Starting download: {repo_id}"}
            )
            job_id = job_service.start_huggingface_download_sync(
                repo_id=repo_id,
                model_type=download_model_type,
                output_dir=output_dir,
                missing_files=None if is_gguf else missing_files,
                gguf_filename=gguf_filename if is_gguf else None,
            )
            return self._poll_headless_download(
                progress,
                job_service,
                job_id,
                repo_id,
                model_path,
                download_model_type,
            )

        except Exception as exc:
            self.logger.error(f"Error during headless download: {exc}")
            self._download_dialog_showing = False
            self.add_to_queue(
                {
                    "_message_type": "download_failed",
                    "data": {"error": str(exc) or "Download failed"},
                }
            )
            return False

    def _prepare_headless_download(self, model_info, model_path, repo_id):
        """Name the model and build its progress/job-service context."""
        from airunner_services.downloads.job_service import DownloadJobService

        self._download_dialog_showing = True

        is_gguf = model_info.get("is_gguf", False)
        gguf_filename = model_info.get("gguf_filename")
        model_name = model_info.get("name", repo_id)

        if is_gguf:
            model_name = f"{model_name} (GGUF)"

        self.logger.info(f"Starting headless download: {model_name}")
        print(f"\n[Download] Model: {model_name}")  # intentional CLI output
        print(f"[Download] Repository: {repo_id}")  # intentional CLI output
        print(f"[Download] Destination: {model_path}\n")  # intentional CLI output

        progress = HeadlessDownloadProgress(model_name, model_path)
        job_service = DownloadJobService()
        download_model_type = "gguf" if is_gguf and gguf_filename else (
            model_info.get("model_type", "llm")
        )
        output_dir = model_path if is_gguf else os.path.dirname(model_path)
        return (
            progress,
            job_service,
            download_model_type,
            output_dir,
            is_gguf,
            gguf_filename,
        )

    def _poll_headless_download(
        self,
        progress,
        job_service,
        job_id,
        repo_id,
        model_path,
        download_model_type,
    ) -> bool:
        """Poll one download job until it completes, fails, or cancels."""
        from airunner_services.utils.job_tracker import JobStatus

        while True:
            job = job_service.get_status_sync(job_id)
            if job is None:
                raise RuntimeError("Download job not found")

            progress.on_progress_updated({"progress": job.progress})

            if job.status is JobStatus.COMPLETED:
                result = job.result or {}
                paths = result.get("paths") or []
                complete_data = {
                    "repo_id": repo_id,
                    "model_path": paths[0] if paths else model_path,
                    "model_type": download_model_type,
                }
                progress.on_download_complete(complete_data)
                self.on_huggingface_download_complete_signal(complete_data)
                self._download_dialog_showing = False
                return True

            if job.status is JobStatus.FAILED:
                error = job.error or "Download failed"
                progress.on_download_failed({"error": error})
                self.logger.error(f"Download failed: {error}")
                self._download_dialog_showing = False
                self.add_to_queue(
                    {
                        "_message_type": "download_failed",
                        "data": {"error": error},
                    }
                )
                return False

            if job.status is JobStatus.CANCELLED:
                progress.on_download_failed(
                    {"error": "Download cancelled"}
                )
                self._download_dialog_showing = False
                self.add_to_queue(
                    {
                        "_message_type": "download_failed",
                        "data": {"error": "Download cancelled"},
                    }
                )
                return False

            time.sleep(0.1)

    def _get_model_info(self, repo_id: str) -> Optional[Dict]:
        """Return model metadata for one repository id."""
        model_id = LLMProviderConfig.get_model_id_for_repo_id("local", repo_id)
        if model_id:
            return LLMProviderConfig.get_model_info("local", model_id)

        self.logger.debug(
            "Model info not found for repo_id %s - using fallback config",
            repo_id,
        )
        return {
            "name": repo_id,
            "repo_id": repo_id,
            "model_type": "llm",
            "setup_quantization": False,
            "quantization_bits": 4,
        }

    def on_huggingface_download_complete_signal(self, data: Dict) -> None:
        """Queue completion so model loading stays on the worker thread."""
        self.add_to_queue(
            {"_message_type": "download_complete", "data": dict(data)}
        )

    def _handle_huggingface_download_complete(self, data: Dict) -> None:
        """Load a completed model and queue waiting requests for retry."""
        self._download_dialog_showing = False
        self._download_dialog = None

        model_path = data.get("model_path", "")
        repo_id = data.get("repo_id", "")

        convert_to_gguf = getattr(self, "_pending_convert_to_gguf", False)
        self._pending_convert_to_gguf = False

        self.logger.info(
            "Download complete for model at: %s (repo_id: %s, "
            "convert_to_gguf: %s)",
            model_path,
            repo_id,
            convert_to_gguf,
        )

        if repo_id == "intfloat/e5-large":
            self.logger.debug("Skipping auto-load for embedding model")
            return

        if convert_to_gguf:
            self.logger.info(
                "Triggering GGUF conversion after safetensors download"
            )
            model_name = (
                self.model_manager.model_name
                if self.model_manager
                else "Unknown Model"
            )
            self.emit_signal(
                SignalCode.LLM_CONVERT_TO_GGUF_SIGNAL,
                {
                    "model_path": model_path,
                    "model_name": model_name,
                    "quantization": "Q4_K_M",
                },
            )
            return

        self._emit_download_complete_message()
        self._auto_load_downloaded_model()

    def _emit_download_complete_message(self) -> None:
        """Emit a completion message through the normal LLM stream path."""
        message = (
            "[Download] Complete. Loading model with automatic quantization...\n"
        )

        try:
            self.api.llm.send_llm_text_streamed_signal(
                LLMResponse(
                    message=message,
                    is_end_of_message=False,
                    is_system_message=True,
                )
            )
        except Exception:
            self.emit_signal(
                SignalCode.LLM_TEXT_STREAMED_SIGNAL,
                {
                    "response": LLMResponse(
                        message=message,
                        is_end_of_message=False,
                        is_system_message=True,
                    )
                },
            )

    def _auto_load_downloaded_model(self) -> None:
        """Load the downloaded model and replay any pending request."""
        if not self.model_manager:
            self.logger.warning(
                "Model manager not available after download - cannot auto-load"
            )
            fail_pending = getattr(self, "_fail_pending_llm_requests", None)
            if callable(fail_pending):
                fail_pending("model manager is unavailable")
            return

        self.logger.info("Triggering automatic model load after download")
        load_success = self.model_manager.load()
        self.logger.info(f"Model load returned: {load_success}")
        if self.model_manager.model_status[ModelType.LLM] != ModelStatus.LOADED:
            error = getattr(self.model_manager, "_last_load_error", None)
            error = error or (
                "model status is "
                f"{self.model_manager.model_status[ModelType.LLM]}"
            )
            self.logger.error("Model failed to load after download: %s", error)
            fail_pending = getattr(self, "_fail_pending_llm_requests", None)
            if callable(fail_pending):
                fail_pending(str(error))
            return

        self.logger.info("Model loaded successfully")
        schedule_retries = getattr(
            self, "_schedule_pending_llm_retries", None
        )
        if callable(schedule_retries):
            schedule_retries()


__all__ = ["HeadlessDownloadProgress", "ModelDownloadMixin"]
