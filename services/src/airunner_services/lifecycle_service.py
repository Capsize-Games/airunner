"""Reusable lifecycle service for headless runtime supervision."""

from __future__ import annotations

import os
import time
from typing import Any, Callable, Optional

from airunner_common.contract_enums import ModelService, ModelStatus, SignalCode
from airunner_common.settings import AIRUNNER_DEFAULT_LLM_HF_PATH, AIRUNNER_LOG_LEVEL
from airunner_services.utils.application import get_logger
from airunner_services.utils.application.create_worker import create_worker
from airunner_services.utils.application.log_hygiene import fingerprint_value

from airunner_services.model_management.model_load_balancer import (
    ModelLoadBalancer,
)
from airunner_services.preload_settings_store import (
    LLMPreloadSettingsStore,
)
from airunner_services.service_worker_manager import ServiceWorkerManager

WorkerFactory = Callable[[type[Any]], Any]
WorkerManagerFactory = Callable[[], Any]

# sqlite reports a first-boot empty database this way; the model loads
# on first request instead, so it stays quiet (issue #2248).
_SCHEMA_NOT_READY_MARKER = "no such table"


def _is_schema_not_ready(exc: BaseException) -> bool:
    """Return True when the database schema has no tables yet."""
    return _SCHEMA_NOT_READY_MARKER in str(exc).lower()


class CoreLifecycleService:
    """Manage worker lifecycle for headless and daemon execution."""

    def __init__(
        self,
        signal_source: Any,
        logger: Optional[Any] = None,
        worker_factory: Optional[WorkerFactory] = None,
        worker_manager_factory: Optional[WorkerManagerFactory] = None,
        balancer_class: type[ModelLoadBalancer] = ModelLoadBalancer,
        preload_settings_store: Optional[LLMPreloadSettingsStore] = None,
    ) -> None:
        self.signal_source = signal_source
        self.logger = logger or get_logger(__name__, AIRUNNER_LOG_LEVEL)
        self._worker_factory = worker_factory or create_worker
        self._worker_manager_factory = (
            worker_manager_factory or self._create_worker_manager
        )
        self._balancer_class = balancer_class
        self._preload_settings_store = (
            preload_settings_store
            or LLMPreloadSettingsStore(logger=self.logger)
        )
        self.worker_manager: Optional[Any] = None
        self.model_load_balancer: Optional[ModelLoadBalancer] = None
        self._initialized = False
        self._preloaded_model_path: Optional[str] = None

    def initialize(self) -> None:
        """Initialize workers and shared lifecycle objects."""
        if self._initialized:
            return
        self.worker_manager = self._worker_manager_factory()
        _ = self.llm_generate_worker
        self._register_rag_handler()
        self._register_llm_load_handler()
        self.model_load_balancer = self._balancer_class(
            self.worker_manager,
            logger=getattr(self.signal_source, "logger", None),
            api=self.signal_source,
        )
        self._attach_state()
        self._initialized = True
        self.logger.info("Headless lifecycle initialized")

    def preload_llm_model(self) -> None:
        """Load the configured local LLM eagerly only when requested.

        The daemon loads lazily by default: the model is loaded on the
        first request that needs it (see ``ensure_llm_model_loaded``), so
        startup is never blocked by a multi-gigabyte model load. Set
        ``AIRUNNER_PRELOAD=1`` to restore eager preloading;
        ``AIRUNNER_NO_PRELOAD=1`` always wins over it.
        """
        if not self._preload_requested():
            self._log_preload_disabled()
            # Still resolve/persist a CLI/env model-path override into
            # settings even when skipping the eager synchronous load,
            # so the lazy first-request load doesn't fall back to
            # whatever a shared settings DB last had persisted (e.g.
            # by a different daemon sharing AIRUNNER_BASE_PATH).
            self._resolve_preload_model_path()
            return
        self._log_preload_environment()
        model_path = self._resolve_preload_model_path()
        if not model_path:
            self.logger.info(
                "No LLM model configured - model will load on first request"
            )
            return
        self._emit_llm_load(model_path)

    def _preload_requested(self) -> bool:
        """Return whether eager LLM preloading was explicitly requested."""
        if os.environ.get("AIRUNNER_NO_PRELOAD") == "1":
            return False
        return os.environ.get("AIRUNNER_PRELOAD") == "1"

    def get_status(self) -> dict[str, Any]:
        """Return lifecycle status for daemon and API inspection."""
        return {
            "lifecycle_initialized": self._initialized,
            "worker_manager_ready": self.worker_manager is not None,
            "model_load_balancer_ready": self.model_load_balancer is not None,
            "loaded_models": self._loaded_model_names(),
            "runtime_registry_ready": bool(
                getattr(self.signal_source, "runtime_registry", None)
            ),
            "embedded_api_server_running": bool(
                getattr(self.signal_source, "api_server_thread", None)
            ),
            "preloaded_model_path": self._preloaded_model_path,
        }

    @property
    def llm_generate_worker(self) -> Any:
        """Return the service-owned LLM worker when initialized."""
        if self.worker_manager is None:
            return None
        return getattr(
            self.worker_manager,
            "_llm_generate_worker",
            None,
        ) or getattr(self.worker_manager, "llm_generate_worker", None)

    def sync_selected_conversation(self, conversation_id: int) -> bool:
        """Forward one selected conversation to the service-owned LLM worker."""
        return self._call_llm_worker_handler(
            "on_llm_load_conversation",
            {"conversation_id": conversation_id},
        )

    def sync_deleted_conversation(self, conversation_id: int) -> bool:
        """Forward one deleted conversation to the service-owned LLM worker."""
        return self._call_llm_worker_handler(
            "on_conversation_deleted_signal",
            {"conversation_id": conversation_id},
        )

    def queue_llm_unload(self, source: str = "daemon_admin_unload") -> bool:
        """Queue one LLM unload through lifecycle-owned worker orchestration."""
        worker = self.llm_generate_worker
        if worker is None:
            return False

        payload = {"source": source}
        request_unload = getattr(worker, "request_unload_after_interrupt", None)
        if callable(request_unload):
            return bool(request_unload(payload))

        return self._interrupt_and_queue_llm_unload(worker, payload)

    def current_llm_model_status(self) -> Any:
        """Return the best known local LLM status from the lifecycle worker."""
        worker = self.llm_generate_worker
        if worker is None:
            return None

        status = self._read_llm_worker_status(worker)
        if status is not None:
            return status

        model_manager = getattr(worker, "_model_manager", None)
        if model_manager is not None and getattr(model_manager, "_chat_model", None) is not None:
            return ModelStatus.LOADED
        return None

    def _create_worker_manager(self) -> ServiceWorkerManager:
        """Build the default service-owned worker container."""
        return ServiceWorkerManager(worker_factory=self._worker_factory)

    def _call_llm_worker_handler(
        self,
        handler_name: str,
        payload: dict[str, Any],
    ) -> bool:
        """Call one named handler on the lifecycle-owned LLM worker."""
        worker = self.llm_generate_worker
        handler = getattr(worker, handler_name, None)
        if not callable(handler):
            return False
        handler(payload)
        return True

    def _interrupt_and_queue_llm_unload(
        self,
        worker: Any,
        payload: dict[str, Any],
    ) -> bool:
        """Interrupt one worker request and queue the unload message."""
        interrupt = getattr(worker, "llm_on_interrupt_process_signal", None)
        queue_unload = getattr(worker, "add_to_queue", None)
        if not callable(interrupt) or not callable(queue_unload):
            return False
        interrupt(payload)
        queue_unload({"_message_type": "llm_unload", "data": payload})
        return True

    def _read_llm_worker_status(self, worker: Any) -> Any:
        """Read the worker-reported LLM model status when available."""
        status_getter = getattr(worker, "current_model_status", None)
        if not callable(status_getter):
            return None
        try:
            return status_getter()
        except Exception as exc:
            # Best-effort status read (issue #2485): None means "unknown"
            # and must never break the caller; debug-log keeps a trace.
            self._log_debug("Worker status read failed: %s", exc)
            return None

    def _register_rag_handler(self) -> None:
        """Register RAG signal forwarding when the signal source supports it."""
        register = getattr(self.signal_source, "register", None)
        handler = getattr(
            self.signal_source,
            "on_rag_load_documents_signal",
            None,
        )
        if callable(register) and callable(handler):
            register(SignalCode.RAG_LOAD_DOCUMENTS, handler)

    def _register_llm_load_handler(self) -> None:
        """Register the daemon-side LLM load signal handler."""
        register = getattr(self.signal_source, "register", None)
        if not callable(register):
            return
        register(SignalCode.LLM_LOAD_SIGNAL, self._on_llm_load_signal)

    def _on_llm_load_signal(self, data: Any) -> None:
        """Dispatch one LLM load request through the lifecycle worker."""
        self.logger.info("LLM_LOAD_SIGNAL received - dispatching model load")
        worker = self.llm_generate_worker
        if worker is None:
            self.logger.error(
                "Cannot load LLM: lifecycle worker is not initialized"
            )
            return
        # Access the lazy ``model_manager`` property first: the private
        # ``_model_manager`` attribute is None on a cold start, and the
        # worker's ``load()`` no-ops when it is unset. The property creates
        # the ``LLMModelManager`` on first access and then ``load()`` drives
        # the real model load, flipping status to LOADED.
        model_manager = getattr(worker, "model_manager", None)
        if model_manager is None:
            self.logger.error("Cannot load LLM: no model manager available")
            return
        model_manager.load()
        try:
            from airunner_common.contract_enums import ModelStatus as _LS
            from airunner_common.contract_enums import ModelType as _LT

            if model_manager.model_status.get(_LT.LLM) == _LS.LOADED:
                updater = getattr(worker, "_update_activity_timestamp", None)
                if callable(updater):
                    updater()
        except Exception:
            pass
        self.logger.info("LLM model load dispatched to worker")

    def _attach_state(self) -> None:
        """Expose lifecycle objects on the signal source for compatibility."""
        setattr(self.signal_source, "_worker_manager", self.worker_manager)
        setattr(self.signal_source, "_model_load_balancer", self.model_load_balancer)
        setattr(self.signal_source, "model_load_balancer", self.model_load_balancer)
        setattr(self.signal_source, "_llm_generate_worker", self.llm_generate_worker)

    def _log_preload_disabled(self) -> None:
        """Log that the model will load lazily on first request."""
        self.logger.info(
            "Model loading deferred to first request (default; set "
            "AIRUNNER_PRELOAD=1 to load at daemon startup)"
        )
        self.logger.info("Models will be loaded on first request")

    def _log_preload_environment(self) -> None:
        """Log best-effort preload environment diagnostics."""
        try:
            from airunner_common.settings import AIRUNNER_DB_URL, DEV_ENV

            self._log_debug(
                "Preload environment diagnostics: db_url_present=%s "
                "DEV_ENV=%s",
                bool(AIRUNNER_DB_URL),
                DEV_ENV,
            )
        except Exception:
            # Reasoned silent pass (issue #2485): this helper is itself
            # best-effort logging, so it cannot log its own failure;
            # a broken diagnostics read must never break preload.
            return

    def _resolve_preload_model_path(self) -> Optional[str]:
        """Resolve and persist the model path used for headless preload."""
        try:
            return self._preload_settings_store.resolve_model_path()
        except Exception as exc:
            if _is_schema_not_ready(exc):
                self.logger.info(
                    "Database schema not ready; LLM preload "
                    "deferred to first request."
                )
                return None
            self.logger.info("Warning: Could not pre-load model: %s", exc)
            self.logger.info("Model will load on first request")
            return None

    def _emit_llm_load(self, model_path: str) -> None:
        """Emit the preload signal for the resolved model path."""
        self._preloaded_model_path = model_path
        self.logger.info("Pre-loading LLM model")
        self._log_debug(
            "Preload signal path (%s)",
            fingerprint_value(model_path, label="model_path"),
        )
        self.logger.info("This may take 30-60 seconds...")
        self.signal_source.emit_signal(
            SignalCode.LLM_LOAD_SIGNAL,
            {"model_path": model_path},
        )
        # The old fixed 5s sleep blocked daemon startup (and therefore the
        # /health endpoint) without waiting for model readiness - the model
        # itself takes 30-60s to load and is dispatched asynchronously to a
        # worker. Keep only a short grace period so the background dispatch
        # is initiated before the API server comes up.
        time.sleep(0.5)
        self.logger.info("Model loading initiated in background")

    def _loaded_model_names(self) -> list[str]:
        """Return lifecycle-owned loaded model names for status inspection."""
        if self.worker_manager is not None:
            loaded_model_names = getattr(
                self.worker_manager,
                "loaded_model_names",
                None,
            )
            if callable(loaded_model_names):
                return loaded_model_names()
        if self.model_load_balancer is None:
            return []
        try:
            loaded = self.model_load_balancer.get_loaded_models()
        except Exception as exc:
            # Best-effort status read (issue #2485): [] means "unknown"
            # and must never break the caller; debug-log keeps a trace.
            self._log_debug("Loaded-models read failed: %s", exc)
            return []
        return [model.name for model in loaded]

    def _log_debug(self, message: str, *args: Any) -> None:
        """Log one debug message when the injected logger supports it."""
        debug = getattr(self.logger, "debug", None)
        if callable(debug):
            debug(message, *args)
