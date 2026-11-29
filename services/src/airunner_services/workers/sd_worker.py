"""Service-owned Stable Diffusion worker."""

import base64
import io
import os
import threading
import time
from functools import partial
from typing import Any, Dict, Optional

import torch
from PIL import Image

from airunner_services.model_management.x4_upscale_manager import (
	X4UpscaleManager,
)
from airunner_services.model_management.zimage_model_manager import (
	ZImageModelManager,
)
from airunner_common.contract_enums import EngineResponseCode
from airunner_common.contract_enums import GeneratorSection
from airunner_common.contract_enums import ModelStatus
from airunner_common.contract_enums import ModelType
from airunner_common.contract_enums import StableDiffusionVersion
from airunner_common.contract_enums import normalize_art_version
from airunner_services.utils.image import convert_image_to_binary
from airunner_services.application_exceptions import PipeNotLoadedException
from airunner_services.art.utils.nsfw_checker import check_images_mandatory
from airunner_services.content_safety import ContentSafetyResult
from airunner_services.content_safety_gate import (
	evaluate_prompt_fields,
	rejection_message,
)
from airunner_services.database.models import AIModels
from airunner_services.database.models import GeneratorSettings
from airunner_services.art.managers.stablediffusion.image_request import ImageRequest
from airunner_services.art.managers.stablediffusion.image_response import ImageResponse
from airunner_services.utils.application.enum_resolver import (
	model_action_type,
)
from airunner_services.utils.application.enum_resolver import signal_code_proxy
from airunner_services.utils.application.get_logger import get_logger
from airunner_services.utils.application.runtime_primitives import QTimer
from airunner_services.utils.memory import apply_cudnn_benchmark
from airunner_services.workers.worker import QueueType, Worker

logger = get_logger(__name__)

# Generic, content-free message surfaced when the mandatory output gate
# withholds daemon art results. It never names a reason code or content.
OUTPUT_WITHHELD_MESSAGE = "Art generation failed"


ModelAction = model_action_type()
SignalCode = signal_code_proxy()

torch.backends.cuda.matmul.allow_tf32 = True


class SDSignalHandlersMixin:
    """Signal and queue routing for the SD worker."""

    def on_tokenizer_load_signal(self, data: Dict = None):
        """Handle a request to load the tokenizer."""
        if self.model_manager:
            self.model_manager.sd_load_tokenizer(data)

    @staticmethod
    def on_sd_cancel_signal(_data: Any = None) -> None:
        """Log an SD cancel signal."""
        logger.info("on_sd_cancel_signal")

    def on_start_auto_image_generation_signal(self, _data: Any = None) -> None:
        """Handle a request to start automatic image generation."""
        pass

    def on_stop_auto_image_generation_signal(self, _data: Any = None) -> None:
        """Handle a request to stop automatic image generation."""
        pass

    def on_do_generate_signal(self, message: Dict):
        """Queue one image generation request."""
        self._update_art_activity_timestamp()
        request_id = message.get("request_id")
        if request_id:
            with self._api_art_request_lock:
                self._queued_api_art_request_ids.add(request_id)
        self.logger.debug(
            "[SDWorker] on_do_generate_signal received, "
            "queuing generate action"
        )
        self.add_to_queue(
            {
                "action": ModelAction.GENERATE,
                "type": ModelType.SD,
                "message": message,
            }
        )

    def add_to_queue(self, message: Any) -> None:
        """Keep the latest-item policy while acknowledging displaced API work."""
        displaced = []
        with self._queue_lock:
            reset_requested = (
                isinstance(message, dict)
                and "options" in message
                and message["options"].get("empty_queue")
            )
            reset_for_latest = self._queue_type_matches("GET_LAST_ITEM")
            if reset_requested or reset_for_latest:
                displaced = [
                    self._api_art_request_from_queued_item(queued)
                    for queued in self.items.values()
                ]
                displaced = [item for item in displaced if item is not None]
                self._reset_queue_locked()
            self.items[self.current_index] = message
            self.queue.put(self.current_index)
            self.current_index += 1
        for request_id, image_request in displaced:
            with self._api_art_request_lock:
                was_cancelled = (
                    request_id in self._cancelled_api_art_request_ids
                )
                self._cancelled_api_art_request_ids.discard(request_id)
                self._queued_api_art_request_ids.discard(request_id)
            callback = getattr(image_request, "callback", None)
            if callable(callback):
                try:
                    callback(
                        "Art generation cancelled"
                        if was_cancelled
                        else "Image generation superseded before start"
                    )
                except Exception as exc:
                    logger.error(
                        "Displaced art callback failed (type=%s)",
                        type(exc).__name__,
                    )

    @staticmethod
    def _api_art_request_from_queued_item(queued):
        """Return a correlated API request carried by one queued item."""
        if not isinstance(queued, dict):
            return None
        message = queued.get("message")
        if not isinstance(message, dict) or queued.get("action") is not ModelAction.GENERATE:
            return None
        request_id = message.get("request_id")
        image_request = message.get("image_request")
        if not request_id or image_request is None:
            return None
        return request_id, image_request

    def request_daemon_unload_after_cancel(self) -> bool:
        """Unload the daemon art runtime after the active job finishes."""
        if self._active_daemon_job_id is None:
            return False
        self._pending_daemon_unload_after_cancel = True
        return True

    def _emit_pending_daemon_unload_if_requested(self) -> None:
        """Emit one deferred unload after a daemon art job exits."""
        if not self._pending_daemon_unload_after_cancel:
            return
        self._pending_daemon_unload_after_cancel = False
        self.emit_signal(SignalCode.SD_UNLOAD_SIGNAL, {})

    def on_interrupt_image_generation_signal(self, _data: Any = None) -> None:
        """Interrupt the active image generation request."""
        request_id = (
            _data.get("request_id")
            if isinstance(_data, dict)
            else None
        )
        if request_id:
            with self._api_art_request_lock:
                is_active = self._active_api_art_request_id == request_id
                is_queued = request_id in self._queued_api_art_request_ids
                if is_active or is_queued:
                    self._cancelled_api_art_request_ids.add(request_id)
            if is_active and self.model_manager:
                self.model_manager.interrupt_image_generation()
            return
        client = self._daemon_client()
        if client is not None and self._active_daemon_job_id is not None:
            try:
                client.cancel_art_job(
                    self._active_daemon_job_id,
                    auto_start=False,
                )
            except RuntimeError:
                pass
            return
        if self.model_manager:
            self.model_manager.interrupt_image_generation()

    def on_change_scheduler_signal(self, data: Dict):
        """Change the scheduler now or defer until generation completes."""
        scheduler_name = data["scheduler"]
        self.update_generator_settings(scheduler=scheduler_name)

        if self._is_generating:
            self.logger.debug(
                "[SCHEDULER] Deferring scheduler change to '%s' until "
                "generation completes",
                scheduler_name,
            )
            self._pending_scheduler = scheduler_name
        elif self.model_manager:
            self.model_manager._load_scheduler(scheduler_name)

    def _apply_scheduler_change(self, scheduler_name: str):
        """Apply a scheduler change after a deferred generation ends."""
        if self.model_manager:
            self.model_manager._load_scheduler(scheduler_name)

    def on_model_status_changed_signal(self, message: Dict) -> None:
        """Handle a model status change for the SD model."""
        if message.get("model") != ModelType.SD:
            return
        if self._model_manager is None:
            return
        if self.__requested_action is ModelAction.CLEAR:
            self.on_unload_art_signal()
        self.__requested_action = ModelAction.NONE

    def start_worker_thread(self) -> None:
        """Start the worker thread and load the model when enabled."""
        if self._art_auto_unload_enabled:
            self._start_art_inactivity_timer()
        if not self.application_settings.sd_enabled:
            return
        model_manager = self.model_manager
        if model_manager is not None:
            model_manager.load()
            try:
                if getattr(model_manager, "model_is_loaded", False):
                    self._update_art_activity_timestamp()
            except Exception:
                pass

    def run(self) -> None:
        """Start the queue loop and the art inactivity timer.

        ``create_worker`` wires ``worker_thread.started`` directly to
        ``run()``, so the timer must start here (not only in
        ``start_worker_thread``, which no production code calls).
        The timer is idempotent, so an extra compatibility-path
        call is harmless.
        """
        self._start_art_inactivity_timer()
        super().run()

    def stop(self) -> None:
        """Stop the queue loop and the art inactivity timer."""
        if self._art_inactivity_timer is not None:
            self._art_inactivity_timer.stop()
        super().stop()


class SDModelLifecycleMixin:
    """Model load/unload/inactivity lifecycle."""

    def load_model_manager(self, data: Dict = None):
        """Load or reload the art model for one request."""
        data = data or {}
        data["settings"] = self.generator_settings
        data = self._process_image_request(data)
        do_reload = data.get("do_reload", False)
        mm = self.model_manager
        self.logger.info(
            "[LOAD] load_model_manager: mm=%s, mm._pipe=%s, "
            "model_is_loaded=%s",
            id(mm),
            getattr(mm, "_pipe", "N/A"),
            mm.model_is_loaded if mm else "N/A",
        )
        image_request = data.get("image_request")
        requested_signature = self._requested_model_signature(image_request)
        if mm and mm.model_is_loaded and requested_signature != (
            self._current_model,
            self._current_version,
            self._current_pipeline,
        ):
            do_reload = True
        if mm and image_request is not None:
            try:
                mm.image_request = image_request
            except Exception:
                pass
        if mm:
            self._run_model_load(mm, do_reload, image_request)
        self._report_model_load_outcome(data, mm)

    def _run_model_load(self, mm, do_reload, image_request) -> None:
        """Reload, load, or verify the model and record its signature."""
        if do_reload:
            self.logger.info("[LOAD] Reloading model")
            mm.reload()
        elif not mm.model_is_loaded:
            self.logger.info(
                "[LOAD] Loading model: path=%s version=%s",
                getattr(image_request, "model_path", None),
                getattr(image_request, "version", None),
            )
            mm.load()
            self.logger.info(
                "[LOAD] load() returned: model_is_loaded=%s "
                "pipe=%s",
                mm.model_is_loaded,
                getattr(mm, "_pipe", "N/A") is not None,
            )
        try:
            self.logger.debug(
                "[LOAD DEBUG] After load: mm._pipe=%s, mm=%s",
                getattr(mm, "_pipe", "N/A"),
                id(mm),
            )
        except Exception:
            pass
        if mm.model_is_loaded:
            self._record_loaded_model_signature(image_request)
            try:
                self._update_art_activity_timestamp()
            except Exception:
                pass

    def _report_model_load_outcome(self, data, mm) -> None:
        """Invoke the generation callback or log the load outcome."""
        if data and mm and mm.model_is_loaded:
            callback = data.get("callback", None)
            if callback is not None:
                self.logger.info(
                    "[LOAD] Model loaded, calling generation "
                    "callback"
                )
                callback(data)
        elif data and mm and self._has_terminal_model_load_failure(mm):
            self.logger.error("[LOAD] Model load FAILED")
            callback = data.get("callback", None)
            if callback is not None:
                callback(data)
        elif data and mm:
            self.logger.info(
                "[LOAD] Model not loaded and not failed — "
                "download may be in progress or loading "
                "still running"
            )

    @staticmethod
    def _has_terminal_model_load_failure(model_manager) -> bool:
        try:
            return (
                model_manager.model_status.get(model_manager.model_type)
                is ModelStatus.FAILED
            )
        except Exception:
            return False

    def _notify_failed_model_load(
        self,
        image_request: Optional[ImageRequest],
    ) -> None:
        err = "Image model failed to load"
        if image_request is not None:
            if getattr(image_request, "model_path", None) == "":
                err = "You must select a model before generating images."
            if image_request.callback:
                image_request.callback(err)
        self.send_missing_model_alert(err)

    def unload(self, data: Dict):
        """Queue a request to unload the art model."""
        self.add_to_queue(
            {
                "action": ModelAction.UNLOAD,
                "type": ModelType.SD,
                "data": data,
            }
        )

    def unload_model_manager(self, data: Dict = None):
        """Unload the current model manager and run any unload callback."""
        with self._model_manager_lock:
            self._unload_model_manager_locked()
        if data:
            callback = data.get("callback", None)
            if callback is not None:
                callback(data)

    def _unload_model_manager_locked(self, force: bool = False):
        # Caller must hold _model_manager_lock. Direct field writes
        # avoid re-acquiring the plain Lock via the model_manager
        # setter, which would deadlock.
        if self._model_manager is not None:
            manager_ref = self._model_manager
            try:
                self._model_manager.unload(force=force)
            except TypeError:
                self._model_manager.unload()
            self._model_manager = None

            if manager_ref is self._sd:
                self.logger.info(">>> Unloading SD model manager")
                self._sd.image_export_worker.stop()
                del self._sd.image_export_worker
                self._sd.image_export_worker = None
                del self._sd
                self._sd = None
            elif manager_ref is self._zimage:
                self.logger.info(">>> Unloading Z-Image model manager")
                self._zimage.image_export_worker.stop()
                del self._zimage.image_export_worker
                self._zimage.image_export_worker = None
                del self._zimage
                self._zimage = None
            elif manager_ref is self._x4_upscaler:
                self.logger.info(">>> Unloading X4 Upscaler model manager")
                self._x4_upscaler.image_export_worker.stop()
                del self._x4_upscaler.image_export_worker
                self._x4_upscaler.image_export_worker = None
                del self._x4_upscaler
                self._x4_upscaler = None

            self._clear_loaded_model_signature()

    @staticmethod
    def _parse_art_timeout() -> int:
        """Return the art idle timeout in seconds (default 300)."""
        try:
            value = int(
                os.environ.get(
                    "AIRUNNER_ART_INACTIVITY_TIMEOUT_SECONDS", "300"
                )
            )
        except ValueError:
            return 300
        return value if value > 0 else 300

    def _update_art_activity_timestamp(self) -> None:
        """Refresh the last-request timestamp for inactivity tracking."""
        self._last_art_request_time = time.time()

    def _start_art_inactivity_timer(self) -> None:
        """Start the inactivity monitoring timer when auto-unload is on."""
        if not self._art_auto_unload_enabled:
            return
        if self._art_inactivity_timer is not None:
            return

        self._art_inactivity_timer = QTimer()
        self._art_inactivity_timer.timeout.connect(
            self._check_art_inactivity
        )
        self._art_inactivity_timer.start(60000)
        self.logger.info(
            "Art auto-unload timer started "
            f"({int(self._art_inactivity_timeout / 60)} minute timeout)"
        )

    def _check_art_inactivity(self) -> None:
        """Unload the art model after extended inactivity when enabled."""
        if not self._art_auto_unload_enabled:
            return
        if self._is_generating:
            return
        if self._active_api_art_request_id is not None:
            return
        if getattr(self, "_queued_api_art_request_ids", None):
            return

        # Hold the lock for the loaded check through the unload so
        # a generation starting in this tick (which needs the lock
        # via the model_manager getter) cannot race the unload.
        # _unload_model_manager_locked writes _model_manager
        # directly instead of via the setter, so the plain Lock
        # is not re-acquired and cannot deadlock.
        with self._model_manager_lock:
            if self._is_generating:
                return
            if self._active_api_art_request_id is not None:
                return
            if getattr(self, "_queued_api_art_request_ids", None):
                return

            manager = self._model_manager
            if manager is None:
                return

            now = time.time()
            if getattr(manager, "model_is_loaded", False):
                if not self._last_art_request_time:
                    self._last_art_request_time = now
                    return
                inactive_time = now - self._last_art_request_time
                if inactive_time >= self._art_inactivity_timeout:
                    self.logger.info(
                        "Art model idle for "
                        f"{int(inactive_time / 60)} minutes - auto-unloading"
                    )
                    self._unload_model_manager_locked(force=True)
                    self._last_art_request_time = None
                return

            try:
                status = manager.model_status.get(manager.model_type)
            except Exception:
                return
            if status is ModelStatus.LOADING:
                if not self._last_art_request_time:
                    self._last_art_request_time = now
                    return
                stuck_time = now - self._last_art_request_time
                if stuck_time >= self._art_inactivity_timeout:
                    self.logger.warning(
                        "Art model stuck in LOADING for "
                        f"{int(stuck_time / 60)} minutes - forcing unload "
                        "to allow retry"
                    )
                    self._unload_model_manager_locked(force=True)
                    self._last_art_request_time = None


class SDLocalGenerationMixin:
    """Local image generation and safety screening."""

    def _content_safety_fields(self, image_request) -> Dict:
        """Return the generation text fields to gate for one request.

        Falls back to ``generator_settings`` when no ``ImageRequest`` is
        attached, mirroring the source ``_process_image_request`` uses.
        """
        if image_request is None:
            settings = getattr(self, "generator_settings", None)
            return {
                "prompt": getattr(settings, "prompt", None),
                "negative_prompt": getattr(settings, "negative_prompt", None),
                "second_prompt": getattr(settings, "second_prompt", None),
                "second_negative_prompt": getattr(
                    settings, "second_negative_prompt", None
                ),
            }
        return {
            "prompt": getattr(image_request, "prompt", None),
            "negative_prompt": getattr(image_request, "negative_prompt", None),
            "second_prompt": getattr(image_request, "second_prompt", None),
            "second_negative_prompt": getattr(
                image_request, "second_negative_prompt", None
            ),
        }

    def _reject_generation(
        self, image_request, gate_result: ContentSafetyResult
    ) -> None:
        """Abort one request via the worker's existing generic error path.

        Only a generic message and a generic reason code are emitted; the
        request text and any matched term are never logged or surfaced.
        Unavailable policy data surfaces the actionable installation/policy
        error instead of the match rejection.
        """
        message = rejection_message(gate_result)
        logger = getattr(self, "logger", None)
        if logger is not None:
            logger.warning(
                "Art generation rejected by content safety policy "
                "(reason=%s)",
                gate_result.reason,
            )
        self.handle_error(message)
        try:
            self.emit_signal(
                SignalCode.APPLICATION_STOP_SD_PROGRESS_BAR_SIGNAL,
                {"do_clear": True},
            )
        except Exception:
            pass
        callback = getattr(image_request, "callback", None)
        if callable(callback):
            callback(message)
        api = getattr(self, "api", None)
        if api is not None:
            api.worker_response(
                code=EngineResponseCode.ERROR,
                message=message,
            )

    @staticmethod
    def _input_images_for_screening(image_request) -> list:
        """Return the resolved input images carried by one request.

        Only slots that actually hold an image are returned (the
        init/reference image and the inpaint/outpaint mask). An empty
        list means the request is text-only and the image gate has
        nothing to screen.
        """
        if image_request is None:
            return []
        images = []
        for slot in ("image", "mask"):
            candidate = getattr(image_request, slot, None)
            if candidate is not None:
                images.append(candidate)
        return images

    def _screen_input_images(
        self, image_request, input_images: list
    ) -> bool:
        """Screen resolved input images; reject and return False if withheld.

        A blocked or unavailable mandatory verdict aborts the request via
        the existing generic rejection path before any dispatch. Screening
        copies are dropped: screening must never preview or export the
        inputs.
        """
        _outputs, _withheld, batch = check_images_mandatory(
            list(input_images)
        )
        if batch.all_allowed:
            self.logger.info(
                "Input-image screen trace (path=signal, text_gate=pass, "
                "input_images=%d, image_gate=pass)",
                len(input_images),
            )
            return True
        self.logger.warning(
            "Art generation rejected by input-image screen (reason=%s)",
            ",".join(batch.reasons),
        )
        self._reject_generation(
            image_request,
            ContentSafetyResult(
                allowed=False, reason=batch.reasons[0], field=None
            ),
        )
        return False

    def _make_request_callbacks(self, original_callback):
        """Build the once-only terminal result callbacks for one request."""
        callback_lock = threading.Lock()
        callback_called = False
        worker_call_finished = False
        callback_result = None

        def deliver_callback(result: Any) -> None:
            """Deliver one result to the original request callback."""
            if callable(original_callback):
                try:
                    original_callback(result)
                except Exception as exc:
                    logger.error(
                        "Art request completion callback failed "
                        "(type=%s)",
                        type(exc).__name__,
                    )

        def complete_once(result: Any) -> None:
            """Record one terminal result for the request callback."""
            nonlocal callback_called, callback_result
            with callback_lock:
                if callback_called:
                    return
                callback_called = True
                callback_result = result
                deliver_now = worker_call_finished
            if deliver_now:
                deliver_callback(result)

        def finish_worker_call(fallback_result: Any = None) -> None:
            """Finish the worker call and deliver the terminal result."""
            nonlocal callback_called, callback_result, worker_call_finished
            with callback_lock:
                if not callback_called:
                    callback_called = True
                    callback_result = fallback_result
                worker_call_finished = True
                result = callback_result
            deliver_callback(result)

        return complete_once, finish_worker_call

    def _generate_image(self, message: Dict):
        """Correlate service API work before entering the shared worker path."""
        request_id = message.get("request_id")
        if not request_id:
            return self._generate_image_owned(message)
        image_request = message.get("image_request")
        original_callback = getattr(image_request, "callback", None)
        complete_once, finish_worker_call = self._make_request_callbacks(
            original_callback
        )

        if image_request is not None and callable(original_callback):
            image_request.callback = complete_once
        with self._api_art_request_lock:
            self._queued_api_art_request_ids.discard(request_id)
            if request_id in self._cancelled_api_art_request_ids:
                self._cancelled_api_art_request_ids.discard(request_id)
                complete_once("Art generation cancelled")
                finish_worker_call()
                return
            self._active_api_art_request_id = request_id
        try:
            try:
                result = self._generate_image_owned(message)
            except Exception as exc:
                logger.error(
                    "Art worker failed before completing request (type=%s)",
                    type(exc).__name__,
                )
                complete_once("Image generation failed")
                result = None
            else:
                # This worker handler is synchronous. Once it returns, no later
                # path owns its callback, so an early-return path must terminate
                # the admitted request instead of leaving its slot held forever.
                complete_once("Image generation ended without a result")
            return result
        finally:
            with self._api_art_request_lock:
                if self._active_api_art_request_id == request_id:
                    self._active_api_art_request_id = None
                self._cancelled_api_art_request_ids.discard(request_id)
            finish_worker_call()

    def _generate_image_owned(self, message: Dict):
        image_request = message.get("image_request")
        # Content-safety input gate: early signal-layer pre-check for
        # every signal-driven art request (GUI path and LLM image-tool
        # path). Runs before daemon forwarding, tracker writes, or model
        # loading so a rejected request has no side effects. The
        # authoritative choke sits in-pipeline (manager _generate and
        # pipeline __call__ entries) and uses the same validator.
        gate_result = evaluate_prompt_fields(
            self._content_safety_fields(image_request)
        )
        if not gate_result.allowed:
            self._reject_generation(image_request, gate_result)
            return
        # Mandatory input-image screen (S10): the final resolved
        # img2img/inpaint/outpaint/reference-image inputs are checked
        # through the shared evaluator seam before daemon forwarding or
        # model loading. The trace records which gate applied so a
        # text-only pass is never mistaken for input-image coverage.
        input_images = self._input_images_for_screening(image_request)
        if input_images:
            if not self._screen_input_images(image_request, input_images):
                return
        else:
            self.logger.info(
                "Input-image screen trace (path=signal, text_gate=pass, "
                "input_images=0, image_gate=skipped_no_inputs)"
            )
        client = self._daemon_client()
        path_label = "daemon" if client is not None else "local"
        self.logger.debug(
            f"[SDWorker._generate_image] path={path_label} "
            f"version={getattr(image_request, 'version', None)} "
            f"model={getattr(image_request, 'model_path', None)}"
        )
        self.logger.info(
            "SDWorker::_generate_image using %s path for version=%s "
            "model=%s",
            "daemon" if client is not None else "local",
            getattr(image_request, "version", None),
            getattr(image_request, "model_path", None),
        )
        if client is not None:
            self._generate_image_via_daemon(message)
            return
        self.logger.debug(
            "[SDWorker._generate_image] Loading model manager locally"
        )
        message["callback"] = self._finalize_do_generate_signal
        self.load_model_manager(message)


class SDDaemonArtMixin:
    """Daemon-backed art generation."""

    def _daemon_client(self):
        api = getattr(self, "api", None)
        if api is None or getattr(api, "headless", False):
            return None
        return getattr(api, "daemon_client", None)

    @staticmethod
    def _encode_daemon_image(image: Optional[Image.Image]) -> Optional[str]:
        """Return one PNG base64 payload for daemon art requests."""
        if image is None:
            return None
        binary = convert_image_to_binary(image.convert("RGB"))
        if not binary:
            return None
        return base64.b64encode(binary).decode("ascii")

    def _generate_image_via_daemon(self, message: Dict) -> None:
        prepared = self._prepare_daemon_art_request(message)
        if prepared is None:
            return
        client, image_request, total_steps, pipeline, image_b64 = prepared
        on_progress = self._make_daemon_progress_callback(total_steps)
        image_bytes, error_message = self._submit_and_wait_daemon_art(
            client, image_request, pipeline, image_b64, on_progress
        )
        self._finish_daemon_art(
            message, image_request, image_bytes, error_message
        )

    def _prepare_daemon_art_request(self, message: Dict):
        """Resolve the daemon client/request or return None when unavailable."""
        client = self._daemon_client()
        image_request = message.get("image_request")
        if client is None or not isinstance(image_request, ImageRequest):
            self.handle_error(
                "No image request available for daemon art generation"
            )
            return None

        total_steps = max(int(image_request.steps or 1), 1)
        pipeline = getattr(
            image_request.generator_section,
            "value",
            GeneratorSection.TXT2IMG.value,
        )
        image_b64 = SDWorker._encode_daemon_image(image_request.image)
        return client, image_request, total_steps, pipeline, image_b64

    def _make_daemon_progress_callback(self, total_steps: int):
        """Build the callback forwarding one daemon's progress updates."""

        def on_progress(status: Dict) -> None:
            """Forward one daemon art progress update."""
            try:
                progress = float(status.get("progress") or 0.0)
            except (TypeError, ValueError):
                return
            self.logger.debug(
                "SDWorker daemon art progress: status=%s progress=%.1f",
                status.get("status"),
                progress,
            )
            step = int(round((progress / 100.0) * total_steps))
            step = max(0, min(total_steps, step))
            if hasattr(self.api, "art"):
                self.api.art.progress_update(step=step, total=total_steps)

        return on_progress

    def _submit_and_wait_daemon_art(
        self, client, image_request, pipeline, image_b64: Optional[str], on_progress
    ):
        """Submit one daemon art job and wait for its image bytes."""
        error_message: Optional[str] = None
        image_bytes: Optional[bytes] = None
        try:
            self.logger.info(
                "Submitting daemon art job for version=%s scheduler=%s "
                "model=%s",
                image_request.version,
                image_request.scheduler,
                image_request.model_path,
            )
            job = client.start_art_generation(
                prompt=image_request.prompt,
                negative_prompt=image_request.negative_prompt or "",
                width=image_request.width,
                height=image_request.height,
                steps=image_request.steps,
                cfg_scale=image_request.scale,
                seed=(
                    None if image_request.random_seed else image_request.seed
                ),
                num_images=image_request.n_samples,
                model=image_request.model_path or None,
                version=image_request.version or None,
                scheduler=image_request.scheduler or None,
                pipeline=pipeline,
                strength=image_request.strength,
                image_b64=image_b64,
                skip_auto_export=True,
            )
            job_id = str(job.get("job_id", "") or "")
            if not job_id:
                raise RuntimeError("Art generation did not return a job id")
            self._active_daemon_job_id = job_id
            self.logger.info("Daemon art job accepted: job_id=%s", job_id)
            image_bytes = client.wait_art_job(
                job_id,
                auto_start=False,
                progress_callback=on_progress,
            )
            self.logger.info(
                "Daemon art job completed: job_id=%s bytes=%s",
                job_id,
                len(image_bytes),
            )
        except RuntimeError as exc:
            error_message = str(exc)
        finally:
            self._active_daemon_job_id = None
        return image_bytes, error_message

    def _finish_daemon_art(
        self,
        message: Dict,
        image_request,
        image_bytes: Optional[bytes],
        error_message: Optional[str],
    ) -> None:
        """Publish, error, or skip one daemon art result with unload egress."""
        if error_message is not None:
            self._handle_daemon_art_error(error_message)
            self._emit_pending_daemon_unload_if_requested()
            return

        if image_bytes is None:
            return

        try:
            self._publish_daemon_art_result(
                message,
                image_request,
                image_bytes,
            )
        finally:
            self._emit_pending_daemon_unload_if_requested()

    def _handle_daemon_art_error(self, message: str) -> None:
        self.handle_error(message)
        if "cancelled" in message.lower():
            self.api.worker_response(
                code=EngineResponseCode.INTERRUPTED,
                message="Image generation interrupted",
            )
            return
        self.send_missing_model_alert(message)
        self.api.worker_response(
            code=EngineResponseCode.ERROR,
            message=message,
        )

    def _publish_daemon_art_result(
        self,
        message: Dict,
        image_request: ImageRequest,
        image_bytes: bytes,
    ) -> None:
        image = self._verify_daemon_art_image(image_bytes, image_request)
        if image is None:
            return
        data = self._daemon_result_data(image_request)
        export_callback = partial(
            SDWorker._queue_post_display_export,
            self,
            image,
            data,
        )
        response = ImageResponse(
            images=[image],
            data=data,
            active_rect=message.get("active_rect"),
            is_outpaint=(
                image_request.generator_section is GeneratorSection.OUTPAINT
            ),
            node_id=image_request.node_id,
            post_display_callback=export_callback,
        )
        sent_to_canvas = False
        if response.node_id is None and hasattr(self.api, "art"):
            try:
                self.api.art.canvas.send_image_to_canvas(response)
                sent_to_canvas = True
            except Exception as exc:
                self.logger.debug(f"Failed to send image to canvas: {exc}")
        if not sent_to_canvas:
            export_callback()
        if image_request.callback:
            image_request.callback(response)
        self.api.worker_response(
            code=EngineResponseCode.IMAGE_GENERATED,
            message=response,
        )

    def _verify_daemon_art_image(self, image_bytes: bytes, image_request: ImageRequest):
        """Verify one daemon image or withhold it and return None."""
        try:
            image = Image.open(io.BytesIO(image_bytes)).copy()
        except Exception as exc:
            self.logger.warning(
                "Daemon art output withheld: result cannot be "
                "verified (%s)",
                type(exc).__name__,
            )
            self._withhold_daemon_art_result(image_request)
            return None
        _outputs, _withheld, batch = check_images_mandatory([image])
        if not batch.all_allowed:
            self.logger.warning(
                "Daemon art output withheld by mandatory image "
                "check (reason=%s)",
                ",".join(batch.reasons),
            )
            self._withhold_daemon_art_result(image_request)
            return None
        return image

    def _withhold_daemon_art_result(
        self,
        image_request: ImageRequest,
    ) -> None:
        """Withhold one daemon art result via the generic error path.

        No canvas handoff, export, or image-bearing response is
        emitted; only a generic message and code leave this path.
        """
        self.handle_error(OUTPUT_WITHHELD_MESSAGE)
        callback = getattr(image_request, "callback", None)
        if callable(callback):
            callback(OUTPUT_WITHHELD_MESSAGE)
        self.api.worker_response(
            code=EngineResponseCode.ERROR,
            message=OUTPUT_WITHHELD_MESSAGE,
        )

    def _queue_post_display_export(
        self,
        image: Image.Image,
        data: Dict,
    ) -> None:
        """Queue auto export after the canvas handoff has been posted."""
        self.image_export_worker.add_to_queue(
            {"images": [image.copy()], "data": data}
        )

    def _daemon_result_data(self, image_request: ImageRequest) -> Dict:
        generator_section = image_request.generator_section
        return {
            "current_prompt": image_request.prompt,
            "current_negative_prompt": image_request.negative_prompt,
            "image_request": image_request,
            "guidance_scale": image_request.scale,
            "num_inference_steps": image_request.steps,
            "model_path": image_request.model_path,
            "version": image_request.version,
            "scheduler_name": image_request.scheduler,
            "strength": image_request.strength,
            "loaded_embeddings": [],
            "is_txt2img": generator_section is GeneratorSection.TXT2IMG,
            "is_img2img": generator_section is GeneratorSection.IMG2IMG,
            "is_inpaint": generator_section is GeneratorSection.INPAINT,
            "is_outpaint": generator_section is GeneratorSection.OUTPAINT,
            "mask_blur": image_request.outpaint_mask_blur,
            "memory_settings_flags": {},
            "application_settings": self.application_settings,
            "path_settings": self.path_settings,
            "metadata_settings": self.metadata_settings,
        }

    def _finalize_do_generate_signal(self, message: Dict):
        if self._check_api_request_cancelled(message):
            return
        mm = self.model_manager
        self.logger.info(
            "[FINALIZE] _finalize_do_generate_signal called: "
            "mm=%s, mm._pipe=%s, model_is_loaded=%s",
            id(mm) if mm else None,
            getattr(mm, "_pipe", "N/A") if mm else "N/A",
            mm.model_is_loaded if mm else "N/A",
        )
        if mm:
            if not self._gate_generation_on_model_state(message, mm):
                return
            self._execute_generate_signal(message, mm)

    def _check_api_request_cancelled(self, message: Dict) -> bool:
        """Return True when the request was cancelled via the API."""
        request_id = message.get("request_id")
        if not request_id:
            return False
        with self._api_art_request_lock:
            cancelled = request_id in self._cancelled_api_art_request_ids
            if cancelled:
                self._cancelled_api_art_request_ids.discard(request_id)
        if cancelled:
            image_request = message.get("image_request")
            callback = getattr(image_request, "callback", None)
            if callable(callback):
                callback("Art generation cancelled")
            return True
        return False

    def _gate_generation_on_model_state(self, message: Dict, mm) -> bool:
        """Return False when generation must not proceed for the model state."""
        if mm.model_is_loaded:
            return True
        if self._has_terminal_model_load_failure(mm):
            self._notify_failed_model_load(message.get("image_request", None))
            return False
        if getattr(mm, "_pipe", None) is not None:
            self.logger.warning(
                "Pipeline present but model status is %s; "
                "proceeding with present pipeline instead of "
                "stranding the request",
                mm.model_status.get(mm.model_type, "unknown"),
            )
            return True
        self.logger.info(
            "Model not loaded yet, skipping generation "
            "(download may be in progress)"
        )
        return False

    def _execute_generate_signal(self, message: Dict, mm) -> None:
        """Run signal handling with error reporting and deferred cleanup."""
        try:
            self._is_generating = True
            mm.handle_generate_signal(message)
        except (PipeNotLoadedException, TypeError) as error:
            error_message = getattr(error, "message", str(error))
            self.handle_error(error_message)
            image_request = message.get("image_request", None)
            err = "Image model failed to load"
            if (
                image_request is not None
                and getattr(image_request, "model_path", None) == ""
            ):
                err = "You must select a model before generating images."
            if image_request is not None and image_request.callback:
                image_request.callback(err)
            self.send_missing_model_alert(err)
        except Exception as error:
            import traceback

            traceback_text = traceback.format_exc()
            error_message = str(error) or f"{type(error).__name__}"
            self.handle_error(
                f"Unexpected error: {error_message}\n{traceback_text}"
            )
            image_request = message.get("image_request", None)
            failure_message = (
                "An unexpected error occurred during image generation. "
                "Please check logs."
            )
            if image_request is not None and image_request.callback:
                image_request.callback(failure_message)
            self.send_missing_model_alert(failure_message)
        finally:
            self._is_generating = False
            self._update_art_activity_timestamp()
            if self._pending_scheduler is not None:
                pending = self._pending_scheduler
                self._pending_scheduler = None
                self.logger.info(
                    "Applying deferred scheduler change to: %s",
                    pending,
                )
                self._apply_scheduler_change(pending)


class SDWorker(
    SDSignalHandlersMixin,
    SDModelLifecycleMixin,
    SDLocalGenerationMixin,
    SDDaemonArtMixin,
    Worker,
):
	"""Load art models and run image generation requests."""

	queue_type = QueueType.GET_LAST_ITEM

	def __init__(self, image_export_worker):
		self.signal_handlers = {
			SignalCode.DO_GENERATE_SIGNAL: self.on_do_generate_signal,
			SignalCode.SD_LOAD_SIGNAL: self.on_load_art_signal,
			SignalCode.INTERRUPT_IMAGE_GENERATION_SIGNAL: (
				self.on_interrupt_image_generation_signal
			),
			SignalCode.CHANGE_SCHEDULER_SIGNAL: (
				self.on_change_scheduler_signal
			),
			SignalCode.MODEL_STATUS_CHANGED_SIGNAL: (
				self.on_model_status_changed_signal
			),
			SignalCode.SD_ART_MODEL_CHANGED: self.on_art_model_changed,
		}
		self.image_export_worker = image_export_worker
		self._zimage: Optional[ZImageModelManager] = None
		self._sd: Optional[object] = None
		self._x4_upscaler: Optional[X4UpscaleManager] = None
		self._model_manager = None
		self._model_manager_lock = threading.Lock()
		self._version: StableDiffusionVersion = StableDiffusionVersion.NONE
		self._current_model = None
		self._current_version = None
		self._current_pipeline = None
		self._pending_scheduler: Optional[str] = None
		self._is_generating = False
		self._active_daemon_job_id: Optional[str] = None
		self._pending_daemon_unload_after_cancel = False
		self._api_art_request_lock = threading.Lock()
		self._active_api_art_request_id: Optional[str] = None
		self._cancelled_api_art_request_ids: set[str] = set()
		self._queued_api_art_request_ids: set[str] = set()
		self._last_art_request_time: Optional[float] = None
		self._art_inactivity_timer: Optional[object] = None
		# Art models (Z-Image weighs several GB in RAM/VRAM) unload
		# after a period without use. Both knobs stay ON/5-minutes
		# by default so idle daemons free the GPU without a restart.
		self._art_inactivity_timeout = self._parse_art_timeout()
		self._art_auto_unload_enabled = (
			os.environ.get("AIRUNNER_ART_AUTO_UNLOAD", "1") == "1"
		)
		super().__init__()
		apply_cudnn_benchmark(self.memory_settings)
		self.__requested_action = ModelAction.NONE
		self._threads = []
		self._workers = []

	@property
	def version(self) -> StableDiffusionVersion:
		"""Return the active art model version."""
		version = self._version
		if version is StableDiffusionVersion.NONE:
			version = StableDiffusionVersion(
				normalize_art_version(self.generator_settings.version)
			)
		if (
			self._version is StableDiffusionVersion.NONE
			and not self.application_settings.sd_enabled
		):
			if version in (StableDiffusionVersion.Z_IMAGE_TURBO,):
				return version
			return StableDiffusionVersion.NONE
		return version

	@version.setter
	def version(self, value: StableDiffusionVersion):
		"""Store the active art model version."""
		self._version = value

	@property
	def model_manager(self) -> Any:
		"""Return the active model manager for the current version."""
		with self._model_manager_lock:
			if self._model_manager is None:
				version = self.version

				if version in (StableDiffusionVersion.Z_IMAGE_TURBO,):
					self._model_manager = self.zimage
				elif version == StableDiffusionVersion.X4_UPSCALER:
					self._model_manager = self.x4_upscaler
				else:
					raise ValueError(
						f"Unsupported Stable Diffusion version: {version}"
					)
			return self._model_manager

	@model_manager.setter
	def model_manager(self, value: Any) -> None:
		"""Store the active model manager."""
		with self._model_manager_lock:
			self._model_manager = value

	@property
	def zimage(self) -> ZImageModelManager:
		"""Return the lazily created Z-Image model manager."""
		if self._zimage is None:
			self._zimage = ZImageModelManager()
			self._zimage.image_export_worker = self.image_export_worker
		return self._zimage

	@property
	def x4_upscaler(self) -> X4UpscaleManager:
		"""Return the lazily created x4 upscaler manager."""
		if self._x4_upscaler is None:
			self._x4_upscaler = X4UpscaleManager()
			self._x4_upscaler.image_export_worker = self.image_export_worker
		return self._x4_upscaler

	def on_input_image_settings_changed_signal(self, data: Dict):
		"""Forward input image setting changes to the model manager."""
		if self.model_manager:
			self.model_manager.settings_changed(data)

	def on_load_art_signal(self, data: Dict = None):
		"""Queue a request to load the art model."""
		self._update_art_activity_timestamp()
		self.add_to_queue(
			{
				"action": ModelAction.LOAD,
				"type": ModelType.SD,
				"data": data,
			}
		)

	def on_art_model_changed(self, data: Dict = None):
		"""Unload the model manager after the art model setting changes."""
		self._invalidate_setting_cache(GeneratorSettings)
		self.unload_model_manager()

	def _requested_model_signature(
		self,
		image_request: Optional[ImageRequest],
	) -> tuple[Optional[str], Optional[str], Optional[str]]:
		"""Return the requested model signature for one generation."""
		model_path = self._get_model_path_from_image_request(image_request)
		if image_request is not None:
			version = getattr(image_request, "version", None)
			pipeline_action = getattr(image_request, "pipeline_action", None)
		else:
			version = getattr(self.generator_settings, "version", None)
			pipeline_action = getattr(
				self.generator_settings,
				"pipeline_action",
				None,
			)
		return model_path, version, pipeline_action

	def _record_loaded_model_signature(
		self,
		image_request: Optional[ImageRequest],
	) -> None:
		"""Record the active model signature after a successful load."""
		(
			self._current_model,
			self._current_version,
			self._current_pipeline,
		) = self._requested_model_signature(image_request)

	def _clear_loaded_model_signature(self) -> None:
		"""Forget the active model signature after unload."""
		self._current_model = None
		self._current_version = None
		self._current_pipeline = None

	def _get_model_path_from_image_request(
		self,
		image_request: Optional[ImageRequest],
	) -> Optional[str]:
		model_path = None

		if image_request is not None:
			model_path = image_request.model_path

		if model_path is None:
			custom_path = getattr(self.generator_settings, "custom_path", None)
			if custom_path is not None and custom_path != "":
				if os.path.exists(custom_path):
					model_path = custom_path

		generator_model = getattr(self.generator_settings, "model", None)
		if (
			model_path is None or model_path == ""
		) and generator_model is not None:
			aimodel = AIModels.objects.get(generator_model)
			if aimodel is not None:
				model_path = aimodel.path

		return model_path

	def _debug_log_model_path_resolution(
		self,
		image_request: Optional[ImageRequest],
		model_path: Optional[str],
	):
		try:
			self.logger.debug(
				"Model path resolution: image_request.model_path=%s "
				"generator_settings.model=%s "
				"generator_settings.custom_path=%s resolved=%s",
				getattr(image_request, "model_path", None),
				getattr(self.generator_settings, "model", None),
				getattr(self.generator_settings, "custom_path", None),
				model_path,
			)
		except Exception:
			pass

	def _process_image_request(self, data: Dict) -> Dict:
		settings = self.generator_settings
		image_request = data.get("image_request", None)
		model_path = self._get_model_path_from_image_request(image_request)
		try:
			self._debug_log_model_path_resolution(image_request, model_path)
		except Exception:
			pass

		if image_request is not None:
			version = normalize_art_version(image_request.version)
			image_request.version = version
		else:
			version = normalize_art_version(settings.version)
			data["image_request"] = ImageRequest(
				pipeline_action=settings.pipeline_action,
				generator_name=settings.generator_name,
				prompt=settings.prompt,
				negative_prompt=settings.negative_prompt,
				second_prompt=settings.second_prompt,
				second_negative_prompt=settings.second_negative_prompt,
				random_seed=settings.random_seed,
				model_path=model_path,
				scheduler=settings.scheduler,
				version=version,
				use_compel=settings.use_compel,
				steps=settings.steps,
				ddim_eta=settings.ddim_eta,
				scale=settings.scale / 100,
				seed=settings.seed,
				strength=settings.strength / 100,
				n_samples=settings.n_samples,
				images_per_batch=settings.images_per_batch,
				clip_skip=settings.clip_skip,
				crops_coords_top_left=settings.crops_coords_top_left,
				negative_crops_coords_top_left=(
					settings.negative_crops_coords_top_left
				),
				original_size=settings.original_size,
				target_size=settings.target_size,
				negative_original_size=settings.negative_original_size,
				negative_target_size=settings.negative_target_size,
				width=self.application_settings.working_width,
				height=self.application_settings.working_height,
			)
		new_version = StableDiffusionVersion(version)
		if new_version is not self.version:
			self.version = new_version
			self._model_manager = None
		return data

	def handle_message(self, message: Optional[Dict] = None) -> None:
		"""Dispatch one queued art action message."""
		if message is None:
			return

		action = message.get("action", None)
		model_type = message.get("type", None)
		data = (
			message.get("message")
			if "message" in message
			else message.get("data", {})
		)

		self.logger.debug(
			"[HANDLE_MESSAGE] action=%s, model_type=%s",
			action,
			model_type,
		)

		if action is None or model_type is None:
			return

		if action is ModelAction.LOAD:
			if model_type is ModelType.SD:
				self.load_model_manager(data)
		elif action == ModelAction.UNLOAD:
			if model_type is ModelType.SD:
				self.unload_model_manager(data)
		elif action is ModelAction.GENERATE:
			if model_type is ModelType.SD:
				self._generate_image(data)

	def handle_error(self, error_message: str) -> None:
		"""Log one SD worker error."""
		self.logger.error(f"SDWorker Error: {error_message}")

	def send_missing_model_alert(self, message: str) -> None:
		"""Emit signals for a missing required model."""
		self.emit_signal(
			SignalCode.APPLICATION_STOP_SD_PROGRESS_BAR_SIGNAL,
			{"do_clear": True},
		)
		self.emit_signal(
			SignalCode.MISSING_REQUIRED_MODELS,
			{
				"title": "Model Not Found",
				"message": message,
			},
		)
