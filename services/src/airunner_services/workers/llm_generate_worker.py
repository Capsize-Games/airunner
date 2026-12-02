"""Service-owned LLM generation worker."""

import os
import queue
import threading
import time
import uuid
from concurrent.futures import Future, InvalidStateError
from typing import Any, Dict, Optional

from airunner_services.llm.workers.mixins import ModelDownloadMixin
from airunner_services.llm.workers.mixins import QuantizationMixin
from airunner_services.llm.workers.mixins import RAGIndexingMixin
from airunner_common.contract_enums import LLMActionType
from airunner_common.contract_enums import ModelService
from airunner_common.contract_enums import ModelStatus
from airunner_common.contract_enums import ModelType
from airunner_common.settings import AIRUNNER_LLM_ON
from airunner_common.llm_response import LLMResponse
from airunner_services.model_management.llm_model_manager import (
	LLMModelManager,
)
from airunner_services.utils.application.enum_resolver import signal_code_proxy
from airunner_services.utils.application.runtime_primitives import QTimer
from airunner_services.workers.worker import Worker
from airunner_services.runtimes.embedding_contracts import (
	EmbeddingWorkerCapacityError,
	EmbeddingWorkerUnavailableError,
)
from airunner_services.runtimes.local_embeddings import (
	MAX_EMBED_TEXT_CHARS,
	verified_e5_client_for_manager,
)


SignalCode = signal_code_proxy(
	{
		"LLM_TEXT_STREAMED_SIGNAL": "llm_text_streamed_signal",
		"LLM_TEXT_GENERATE_REQUEST_SIGNAL": (
			"llm_text_generate_request_signal"
		),
		"LLM_CLEAR_HISTORY_SIGNAL": (
			"llm_clear_history_signal"
		),
		"RAG_INDEX_ALL_DOCUMENTS": (
			"rag_index_all_documents_signal"
		),
		"RAG_INDEX_SELECTED_DOCUMENTS": (
			"rag_index_selected_documents_signal"
		),
		"RAG_INDEXING_PROGRESS": "rag_indexing_progress_signal",
		"RAG_INDEXING_COMPLETE": "rag_indexing_complete_signal",
		"RAG_INDEX_CANCEL": "rag_index_cancel_signal",
		"RAG_DELETE_DOCUMENT": "rag_delete_document_signal",
	}
)


class LLMEmbeddingWorkerMixin:
    """Embedding request submission and handling."""

    def submit_embedding_documents(
        self, texts: list[str]
    ) -> tuple[str, Future]:
        """Queue an E5 embedding request on the model-owning worker."""
        if not isinstance(texts, list) or not 1 <= len(texts) <= 64:
            raise ValueError("embedding batch size is invalid")
        if any(
            not isinstance(text, str)
            or not text.strip()
            or len(text) > MAX_EMBED_TEXT_CHARS
            for text in texts
        ):
            raise ValueError("embedding input is invalid")

        request_id = uuid.uuid4().hex
        future = Future()
        cancel_event = threading.Event()
        with self._embedding_requests_lock:
            if not self._accept_embedding_requests:
                raise EmbeddingWorkerUnavailableError(
                    "LLM worker is shutting down"
                )
            if len(self._embedding_requests) >= 4:
                raise EmbeddingWorkerCapacityError(
                    "LLM embedding queue is full"
                )
            self._embedding_requests[request_id] = {
                "future": future,
                "cancel_event": cancel_event,
            }
            try:
                self.add_to_queue(
                    {
                        "_message_type": "embedding",
                        "request_id": request_id,
                        "texts": list(texts),
                    }
                )
            except Exception:
                self._embedding_requests.pop(request_id, None)
                raise
        return request_id, future

    def cancel_embedding_request(self, request_id: str) -> bool:
        """Cancel a queued embedding or mark active work abandoned."""
        with self._embedding_requests_lock:
            task = self._embedding_requests.get(request_id)
            if task is None:
                return False
            task["cancel_event"].set()
            future = task["future"]
            cancelled_before_start = future.cancel()
            if cancelled_before_start:
                with self._queue_lock:
                    retained = []
                    while True:
                        try:
                            index = self.queue.get_nowait()
                        except queue.Empty:
                            break
                        message = self.items.get(index)
                        if (
                            isinstance(message, dict)
                            and message.get("_message_type") == "embedding"
                            and message.get("request_id") == request_id
                        ):
                            self.items.pop(index, None)
                        else:
                            retained.append(index)
                    for index in retained:
                        self.queue.put(index)
                    self._embedding_requests.pop(request_id, None)
            return True

    def _handle_embedding_message(self, message: dict) -> None:
        """Embed on the owning worker thread using its shared RAG model."""
        request_id = message.get("request_id")
        with self._embedding_requests_lock:
            task = self._embedding_requests.get(request_id)
            if task is None or task["cancel_event"].is_set():
                return
            future = task["future"]
            if not future.set_running_or_notify_cancel():
                self._embedding_requests.pop(request_id, None)
                return

        try:
            manager = self.model_manager
            with manager.runtime_activity_lock:
                client = verified_e5_client_for_manager(manager)
                vectors = client.embed_documents(message["texts"])
            if task["cancel_event"].is_set():
                future.set_exception(EmbeddingWorkerUnavailableError(
                    "embedding request was cancelled"
                ))
            else:
                future.set_result((client.identity, vectors))
        except Exception as exc:
            if not future.done():
                try:
                    future.set_exception(exc)
                except InvalidStateError:
                    pass
        finally:
            with self._embedding_requests_lock:
                self._embedding_requests.pop(request_id, None)


class LLMModelPropertiesMixin:
    """Model accessors for the LLM worker."""

    @property
    def use_openrouter(self) -> bool:
        """Return whether the worker is configured for OpenRouter."""
        return (
            self.llm_generator_settings.model_service
            == ModelService.OPENROUTER.value
        )

    @property
    def use_ollama(self) -> bool:
        """Return whether the worker is configured for Ollama."""
        return (
            self.llm_generator_settings.model_service
            == ModelService.OLLAMA.value
        )

    @property
    def has_model_manager(self) -> bool:
        """Return whether the unified model manager is initialized."""
        return self._model_manager is not None

    def current_model_status(self) -> Optional[ModelStatus]:
        """Return the current local LLM status without creating a manager."""
        if self._model_manager is None:
            return None
        return self._model_manager.model_status.get(ModelType.LLM)

    @property
    def model_manager(self) -> LLMModelManager:
        """Return the shared model manager configured for the active backend."""
        with self._model_manager_lock:
            if self._model_manager is None:
                self._model_manager = LLMModelManager()

                if self.use_openrouter:
                    self._model_manager.llm_settings.use_local_llm = False
                    self._model_manager.llm_settings.use_openrouter = True
                elif self.use_ollama:
                    self._model_manager.llm_settings.use_local_llm = False
                    self._model_manager.llm_settings.use_ollama = True
                else:
                    self._model_manager.llm_settings.use_local_llm = True

            return self._model_manager

    @property
    def local_model_manager(self) -> LLMModelManager:
        """Return a model manager forced into local execution mode."""
        manager = LLMModelManager()
        manager.llm_settings.use_local_llm = True
        manager.llm_settings.use_openrouter = False
        manager.llm_settings.use_ollama = False
        return manager


class LLMRagDocumentsMixin:
    """RAG document loading for the LLM worker."""

    def on_rag_load_documents_signal(self, data: Dict) -> None:
        """Load one document batch into the RAG engine."""
        self.logger.debug("Worker received RAG signal!")
        manager = self.model_manager
        self.logger.debug(
            f"Model manager ready (type: {type(manager).__name__})"
        )

        if data.get("clear_documents", False):
            self.logger.debug("Clearing RAG documents")
            self._clear_rag_documents()

        documents = data.get("documents", [])
        if documents:
            self.logger.debug(f"Loading {len(documents)} documents into RAG")
            self._load_documents_into_rag(documents)
            self.logger.info(f"✓ Loaded {len(documents)} documents into RAG")

    def _clear_rag_documents(self) -> None:
        """Clear all previously indexed RAG documents."""
        if hasattr(self.model_manager, "clear_rag_documents"):
            self.model_manager.clear_rag_documents()

    def _load_documents_into_rag(self, documents: list) -> None:
        """Load one iterable of documents into the RAG engine."""
        for doc in documents:
            try:
                if isinstance(doc, str) and os.path.exists(doc):
                    self.model_manager.load_file_into_rag(doc)
                    continue

                if isinstance(doc, (bytes, bytearray)):
                    self.model_manager.load_bytes_into_rag(
                        doc,
                        source_name="upload",
                        file_ext=".epub",
                    )
                    continue

                if isinstance(doc, dict) and "content" in doc:
                    self._load_dict_document_into_rag(doc)
                    continue

                if isinstance(doc, str) and (
                    "<html" in doc.lower()
                    or "<body" in doc.lower()
                    or len(doc) > 100
                ):
                    self.model_manager.load_html_into_rag(doc)
                    continue

                self.model_manager.load_html_into_rag(str(doc))
            except Exception as error:
                self.logger.error(
                    f"Failed to load RAG document {repr(doc)}: {error}"
                )

    def _load_dict_document_into_rag(self, doc: dict) -> None:
        """Load one dict-shaped document into RAG by its file type."""
        file_type = doc.get("file_type", "")
        content = doc.get("content")
        source_name = doc.get("source_name", "web_content")
        if file_type.lower() in [".html", "html"]:
            self.model_manager.load_file_into_rag(
                content,
                source_name=source_name,
            )
            return
        if file_type.lower() in [
            ".epub",
            "epub",
            ".mobi",
            "mobi",
            ".pdf",
            "pdf",
        ]:
            self._load_bytes_document_into_rag(content, file_type, doc)
            return
        self.model_manager.load_html_into_rag(
            str(content),
            source_name=source_name,
        )

    def _load_bytes_document_into_rag(self, content, file_type, doc) -> None:
        """Load one bytes-or-text document with its normalized extension."""
        content_bytes = (
            content
            if isinstance(content, (bytes, bytearray))
            else str(content).encode("utf-8")
        )
        normalized_ext = str(file_type).lower()
        if not normalized_ext.startswith("."):
            normalized_ext = f".{normalized_ext}"
        self.model_manager.load_bytes_into_rag(
            content_bytes,
            source_name=doc.get(
                "source_name",
                f"{normalized_ext.removeprefix('.')}" + "_upload",
            ),
            file_ext=normalized_ext,
        )


class LLMLifecycleMixin:
    """Inactivity and unload lifecycle for the LLM worker."""

    def _start_inactivity_timer(self) -> None:
        """Start the inactivity monitoring timer when auto-unload is on."""
        if not self._auto_unload_enabled:
            return
        if self._inactivity_timer is not None:
            return

        self._inactivity_timer = QTimer()
        self._inactivity_timer.timeout.connect(self._check_inactivity)
        self._inactivity_timer.start(60000)
        self.logger.info(
            "LLM auto-unload timer started "
            f"({int(self._inactivity_timeout / 60)} minute timeout)"
        )

    def _check_inactivity(self) -> None:
        """Unload the model after extended inactivity when enabled."""
        if not self._auto_unload_enabled:
            return

        if not self._model_manager or not self.has_model_manager:
            return

        try:
            status = self._model_manager.model_status.get(ModelType.LLM)
        except Exception:
            return

        now = time.time()
        if status == ModelStatus.LOADED:
            if not self._last_request_time:
                self._last_request_time = now
                return
            inactive_time = now - self._last_request_time
            if inactive_time >= self._inactivity_timeout:
                self.logger.info(
                    f"LLM model idle for {int(inactive_time/60)} minutes - auto-unloading"
                )
                self.unload_llm()
                self._last_request_time = None
            return

        if status == ModelStatus.LOADING:
            if not self._last_request_time:
                self._last_request_time = now
                return
            stuck_time = now - self._last_request_time
            if stuck_time >= self._inactivity_timeout:
                self.logger.warning(
                    "LLM model stuck in LOADING for "
                    f"{int(stuck_time/60)} minutes - forcing unload "
                    "to allow retry"
                )
                try:
                    try:
                        self._model_manager.unload(force=True)
                    except TypeError:
                        self._model_manager.unload()
                except Exception:
                    self.logger.exception(
                        "Forced LLM unload after stuck LOADING failed"
                    )
                self._last_request_time = None
            return

    def _update_activity_timestamp(self) -> None:
        """Refresh the last-request timestamp for inactivity tracking."""
        self._last_request_time = time.time()

    def on_quit_application_signal(self, data: Optional[Dict] = None) -> None:
        """Unload the model and stop the worker during application shutdown."""
        self.logger.debug("Quitting LLM")
        self.running = False
        if self._inactivity_timer is not None:
            self._inactivity_timer.stop()
        if self._model_manager:
            self._model_manager.unload()
        if self._llm_thread is not None:
            self._llm_thread.join()

    def on_llm_on_unload_signal(self, data: Optional[Dict] = None) -> None:
        """Handle one queued unload request."""
        self.unload_llm(data)

    def request_unload_after_interrupt(
        self,
        data: Optional[Dict] = None,
    ) -> bool:
        """Interrupt the current request and queue one unload."""
        if self._model_manager is None:
            return False

        request_data = dict(data or {})
        self.llm_on_interrupt_process_signal(request_data)
        self._pending_unload_request = request_data
        if self._pending_llm_request is None:
            self._queue_pending_unload_request()
        return True

    def _queue_pending_unload_request(self) -> None:
        """Queue any unload requested during or after interruption."""
        if self._pending_unload_request is None:
            return

        request_data = self._pending_unload_request
        self._pending_unload_request = None
        self.add_to_queue(
            {
                "_message_type": "llm_unload",
                "data": request_data,
            }
        )

    def unload_llm(self, data: Optional[Dict] = None) -> None:
        """Unload the LLM model and execute an optional callback."""
        if not self._model_manager:
            return
        data = data or {}
        self._model_manager.unload()
        callback = data.get("callback", None)
        if callback:
            callback(data)


class LLMPendingRequestMixin:
    """Pending request lifecycle and retry scheduling."""

    def _set_pending_llm_request(self, message) -> None:
        """Track requests awaiting model readiness without replacing peers."""
        with self._queue_lock:
            if message is None:
                for request_id in tuple(self._pending_llm_requests):
                    self._clear_pending_llm_request_locked(request_id)
                return
            request_id = self._llm_request_id(message)
            if request_id:
                self._pending_llm_requests[request_id] = message
                self._pending_llm_request = next(
                    iter(self._pending_llm_requests.values()), None
                )

    def _clear_pending_llm_request_locked(self, request_id: str) -> bool:
        """Drop one pending request; caller holds ``_queue_lock``."""
        removed = self._pending_llm_requests.pop(request_id, None) is not None
        self._forget_retry_waiting_locked(request_id)
        self._retry_enqueued_epoch.pop(request_id, None)
        if self._llm_request_id(self._pending_llm_request) == request_id:
            self._pending_llm_request = next(
                iter(self._pending_llm_requests.values()), None
            )
        return removed

    def _forget_retry_waiting_locked(self, request_id: str) -> None:
        """Remove one request from waiting state; caller holds ``_queue_lock``."""
        self._retry_waiting_request_ids.discard(request_id)
        try:
            self._retry_waiting_order.remove(request_id)
        except ValueError:
            pass

    def _clear_pending_llm_request(self, request_id: str) -> bool:
        """Clear one request from retry state."""
        with self._queue_lock:
            return self._clear_pending_llm_request_locked(request_id)

    def _mark_request_waiting_for_download(self, request_id: str, message: Dict) -> str:
        """Retain a retryable request and queue it after a completed model load."""
        with self._queue_lock:
            with self._active_request_lock:
                if request_id in self._cancelled_request_ids:
                    self._clear_pending_llm_request_locked(request_id)
                    return "cancelled"
                self._pending_llm_requests.setdefault(request_id, message)
                self._pending_llm_request = next(
                    iter(self._pending_llm_requests.values()), None
                )
                last_epoch = self._retry_enqueued_epoch.get(request_id, 0)
                if self._download_epoch > last_epoch:
                    self._enqueue_retry_locked(request_id)
                    return "queued"
                if self._download_epoch > 0 and last_epoch == self._download_epoch:
                    self._clear_pending_llm_request_locked(request_id)
                    return "exhausted"
                if request_id not in self._retry_waiting_request_ids:
                    self._retry_waiting_request_ids.add(request_id)
                    self._retry_waiting_order.append(request_id)
                return "waiting"

    def _enqueue_retry_locked(self, request_id: str) -> None:
        """Append one retry to the worker FIFO; caller holds ``_queue_lock``."""
        message = self._pending_llm_requests.get(request_id)
        if message is None or request_id in self._cancelled_request_ids:
            self._clear_pending_llm_request_locked(request_id)
            return
        index = self.current_index
        self.items[index] = message
        self.queue.put(index)
        self.current_index += 1
        self._retry_enqueued_epoch[request_id] = self._download_epoch
        self._forget_retry_waiting_locked(request_id)

    def _schedule_pending_llm_retries(self) -> None:
        """Queue all waiting requests after a successful model load."""
        with self._queue_lock:
            with self._active_request_lock:
                self._download_epoch += 1
                for request_id in tuple(self._retry_waiting_order):
                    if (
                        self._retry_enqueued_epoch.get(request_id, 0)
                        < self._download_epoch
                    ):
                        self._enqueue_retry_locked(request_id)

    def _fail_pending_llm_requests(self, error: str) -> None:
        """Finish each waiting request if its model cannot be loaded."""
        with self._queue_lock:
            pending = list(self._pending_llm_requests.items())
            request_ids = {request_id for request_id, _message in pending}
            retained_indexes: list[int] = []
            while True:
                try:
                    index = self.queue.get_nowait()
                except queue.Empty:
                    break
                if self._llm_request_id(self.items.get(index)) in request_ids:
                    self.items.pop(index, None)
                else:
                    retained_indexes.append(index)
            for index in retained_indexes:
                self.queue.put(index)
            for request_id in request_ids:
                self._clear_pending_llm_request_locked(request_id)

        for request_id, message in pending:
            request_data = message.get("request_data", {})
            action = request_data.get("action")
            if not isinstance(action, LLMActionType):
                action = LLMActionType.CHAT
            response = LLMResponse(
                message=f"Error: model download or load failed: {error}",
                is_first_message=True,
                is_end_of_message=True,
                sequence_number=0,
                action=action,
                request_id=request_id,
                is_system_message=True,
            )
            self.emit_signal(
                SignalCode.LLM_TEXT_STREAMED_SIGNAL,
                {"response": response, "request_id": request_id},
            )


class LLMGenerateWorker(
    LLMEmbeddingWorkerMixin,
    LLMModelPropertiesMixin,
    LLMRagDocumentsMixin,
    LLMLifecycleMixin,
    LLMPendingRequestMixin,
    RAGIndexingMixin,
    QuantizationMixin,
    ModelDownloadMixin,
    Worker,
):
	"""Orchestrate LLM requests, model loading, and retry behavior."""

	def __init__(self):
		"""Initialize worker state and deferred LLM lifecycle helpers."""
		self.signal_handlers = self._build_signal_handlers()
		self._initialize_worker_state()
		super().__init__()
		self._llm_thread = None
		self._initialize_lifecycle_state()

	def _build_signal_handlers(self):
		"""Return the signal-code to handler mapping for this worker."""
		return {
			SignalCode.LLM_TEXT_GENERATE_REQUEST_SIGNAL: (
				self.on_llm_request_signal
			),
			SignalCode.LLM_CLEAR_HISTORY_SIGNAL: (
				self.on_llm_clear_history_signal
			),
			SignalCode.RAG_INDEX_ALL_DOCUMENTS: (
				self.on_rag_index_all_documents_signal
			),
			SignalCode.RAG_INDEX_SELECTED_DOCUMENTS: (
				self.on_rag_index_selected_documents_signal
			),
			SignalCode.RAG_INDEXING_PROGRESS: (
				self.on_rag_indexing_progress_signal
			),
			SignalCode.RAG_INDEXING_COMPLETE: (
				self.on_rag_indexing_complete_signal
			),
			SignalCode.RAG_INDEX_CANCEL: (
				self.on_rag_index_cancel_signal
			),
			SignalCode.RAG_DELETE_DOCUMENT: (
				self.on_rag_delete_document_signal
			),
			SignalCode.LLM_MODEL_DOWNLOAD_REQUIRED: (
				self.on_llm_model_download_required_signal
			),
		}

	def _initialize_worker_state(self):
		"""Initialize request, download, and embedding state."""
		self._model_manager: Optional[LLMModelManager] = None
		self._model_manager_lock = threading.Lock()
		self._interrupted = False
		self._download_dialog_showing = False
		self._download_dialog = None
		self._pending_llm_request = None
		self._pending_llm_requests: dict[str, Dict] = {}
		self._retry_waiting_request_ids: set[str] = set()
		self._retry_waiting_order: list[str] = []
		self._retry_enqueued_epoch: dict[str, int] = {}
		self._download_epoch = 0
		self._active_request_lock = threading.RLock()
		self._active_llm_request_id = None
		self._cancelled_request_ids: set[str] = set()
		self._embedding_requests: dict[str, dict] = {}
		self._embedding_requests_lock = threading.Lock()
		self._accept_embedding_requests = True
		self._pending_unload_request: Optional[Dict] = None
		self.manager_thread: Optional[object] = None
		self.download_manager = None

	def _initialize_lifecycle_state(self):
		"""Initialize LLM thread and inactivity lifecycle state."""

		self._last_request_time: Optional[float] = None
		self._inactivity_timer: Optional[object] = None
		# The LAN daemon deployment unloads the local GGUF model after 10
		# minutes of inactivity. Both knobs stay OFF/5-minutes by default so
		# existing deployments behave identically unless they opt in.
		self._inactivity_timeout = int(
			os.environ.get("AIRUNNER_LLM_INACTIVITY_TIMEOUT_SECONDS", "300")
		)
		self._auto_unload_enabled = (
			os.environ.get("AIRUNNER_LLM_AUTO_UNLOAD", "0") == "1"
		)

	def on_conversation_deleted_signal(self, data: Dict) -> None:
		"""Forward conversation deletion to the model manager."""
		self.model_manager.on_conversation_deleted(data)

	def on_section_changed_signal(self, data: Dict = None) -> None:
		"""Forward section changes to the model manager."""
		self.model_manager.on_section_changed()

	def on_llm_model_changed_signal(self, data: Dict) -> None:
		"""Unload only when a model change explicitly requests reload."""
		if not isinstance(data, dict) or not data.get("reload_runtime"):
			return

		if self._model_manager:
			self._model_manager.unload()

	def on_llm_load_model_signal(self, data: Dict) -> None:
		"""Handle a queued model-load request."""
		self._load_llm_thread(data)

	def on_llm_clear_history_signal(self, data: Optional[Dict] = None) -> None:
		"""Forward the clear-history request to the model manager."""
		if self._model_manager:
			self._model_manager.clear_history(data)

	def on_llm_request_signal(self, message: dict) -> None:
		"""Queue one incoming LLM request for generation."""
		self.logger.info(
			f"Received LLM request signal: {list(message.keys())}"
		)
		if self._interrupted:
			self.logger.info("Clearing interrupt flag - new message received")
			self._interrupted = False

		request_id = message.get("request_id") or str(uuid.uuid4())
		message["request_id"] = request_id
		if isinstance(message.get("request_data"), dict):
			message["request_data"].setdefault("request_id", request_id)
		self.logger.debug(f"Assigned request_id={request_id} to incoming request")

		self._update_activity_timestamp()
		if self._request_cancelled(request_id):
			return
		self.add_to_queue(message)
		self.logger.info("Added request to queue")

	def llm_on_interrupt_process_signal(self, data: Any = None) -> None:
		"""Interrupt the active generation and clear queued work."""
		self._interrupted = True
		self.clear_queue()
		self.logger.info("Interrupted and cleared LLM generation queue")

		if hasattr(self, "_model_manager") and self._model_manager is not None:
			self.logger.info(
				f"Calling do_interrupt on model_manager {id(self._model_manager)}"
			)
			try:
				self._model_manager.do_interrupt()
			except Exception as error:
				self.logger.error(
					f"Error calling do_interrupt(): {error}",
					exc_info=True,
				)
		else:
			self.logger.warning("Model manager not available for interrupt")

	def on_llm_add_chatbot_response_to_history(self, message: Dict) -> None:
		"""Add one chatbot response to the conversation history."""
		self.model_manager.add_chatbot_response_to_history(message)

	def on_llm_load_conversation(self, message: Dict) -> None:
		"""Load one conversation into the model manager."""
		try:
			self.model_manager.load_conversation(message)
		except Exception as error:
			self.logger.error(f"Error in on_load_conversation: {error}")

	def start_worker_thread(self) -> None:
		"""Start the worker thread if LLM is enabled.

		Kept as a legacy compatibility hook: the daemon bootstrap does not
		call this method (``create_worker`` connects ``worker_thread.started``
		directly to ``run()``), so the inactivity timer is also started from
		``run()`` to guarantee it fires in real deployments.
		"""
		if self.application_settings.llm_enabled or AIRUNNER_LLM_ON:
			self._load_llm_thread()
		if self._auto_unload_enabled:
			self._start_inactivity_timer()

	def run(self) -> None:
		"""Start the queue-processing loop and the inactivity timer.

		``create_worker`` wires ``worker_thread.started.connect(self.run)``,
		so this is the real daemon bootstrap entry point. Starting the idle
		auto-unload timer here (instead of only in ``start_worker_thread``,
		which no production code calls) is what makes the LAN-daemon 10-minute
		auto-unload actually work. The timer is idempotent, so any extra call
		from a compatibility path is harmless.
		"""
		self._start_inactivity_timer()
		super().run()

	def stop(self) -> None:
		"""Stop the queue loop, the inactivity timer, and finish."""
		with self._embedding_requests_lock:
			self._accept_embedding_requests = False
			request_ids = list(self._embedding_requests)
		for request_id in request_ids:
			self.cancel_embedding_request(request_id)
		if self._inactivity_timer is not None:
			self._inactivity_timer.stop()
		super().stop()

	@staticmethod
	def _llm_request_id(message) -> Optional[str]:
		if not isinstance(message, dict) or not message.get("llm_request"):
			return None
		request_data = message.get("request_data")
		if not isinstance(request_data, dict):
			return None
		return message.get("request_id")

	def get_next_item(self) -> Any:
		"""Pop one item only when no other request owns the worker."""
		with self._queue_lock:
			with self._active_request_lock:
				if self._active_llm_request_id is not None:
					return None
				try:
					index = self.queue.get_nowait()
				except queue.Empty:
					return None
				message = self.items.pop(index, None)
				request_id = self._llm_request_id(message)
				if request_id:
					self._active_llm_request_id = request_id
				return message

	def cancel_request(self, request_id: str) -> bool:
		"""Cancel only this request, without clearing another queued request."""
		if not isinstance(request_id, str) or not request_id:
			return False
		with self._queue_lock:
			with self._active_request_lock:
				if self._active_llm_request_id == request_id:
					manager = self._model_manager
					self._cancelled_request_ids.add(request_id)
					cancel = getattr(manager, "cancel_request", None)
					if callable(cancel):
						cancel(request_id)
					was_active = True
				else:
					was_active = False

				queued_indexes: list[int] = []
				retained_indexes: list[int] = []
				while True:
					try:
						index = self.queue.get_nowait()
					except queue.Empty:
						break
					if self._llm_request_id(self.items.get(index)) == request_id:
						queued_indexes.append(index)
						self.items.pop(index, None)
					else:
						retained_indexes.append(index)
				for index in retained_indexes:
					self.queue.put(index)

				pending = self._clear_pending_llm_request_locked(request_id)
			return bool(was_active or queued_indexes or pending)

	def _request_cancelled(self, request_id: Optional[str]) -> bool:
		if not request_id:
			return False
		with self._active_request_lock:
			return request_id in self._cancelled_request_ids

	def handle_message(self, message: Dict) -> None:
		"""Handle one message under request-owned cancellation tracking."""
		request_id = message.get("request_id") if isinstance(message, dict) else None
		is_llm_request = bool(
			request_id
			and isinstance(message, dict)
			and isinstance(message.get("request_data"), dict)
			and message.get("llm_request")
		)
		if not is_llm_request:
			return self._handle_message(message)

		with self._queue_lock:
			with self._active_request_lock:
				if self._active_llm_request_id not in (None, request_id):
					self.logger.warning("Skipping overlapping LLM request handoff")
					return
				self._active_llm_request_id = request_id
				if request_id in self._cancelled_request_ids:
					self._cancelled_request_ids.discard(request_id)
					self._active_llm_request_id = None
					return

		try:
			return self._handle_message(message)
		finally:
			with self._queue_lock:
				with self._active_request_lock:
					if self._active_llm_request_id == request_id:
						self._active_llm_request_id = None
					self._cancelled_request_ids.discard(request_id)

	def _handle_message(self, message: Dict) -> None:
		"""Process queued messages for LLM generation."""
		message_type = message.get("_message_type")
		if self._handle_control_message(message, message_type):
			return

		if self._interrupted:
			self.logger.info("Skipping message - worker interrupted")
			return

		self._handle_llm_request(message)

	def _handle_control_message(self, message: Dict, message_type: str | None) -> bool:
		"""Dispatch model and download lifecycle messages away from requests."""
		if message_type == "embedding":
			self._handle_embedding_message(message)
		elif message_type == "llm_load":
			self.on_llm_load_model_signal(message.get("data", {}))
		elif message_type == "llm_unload":
			self.on_llm_on_unload_signal(message.get("data", {}))
		elif message_type == "download_complete":
			self.logger.info("Processing download complete message from queue")
			self._handle_huggingface_download_complete(message.get("data", {}))
		elif message_type == "download_failed":
			self._download_dialog_showing = False
			self._fail_pending_llm_requests(
				str(message.get("data", {}).get("error") or "download failed")
			)
		else:
			return False
		return True

	def _handle_llm_request(self, message: Dict) -> None:
		"""Prepare, execute, and resolve one owned LLM request."""
		request_id = message.get("request_id")
		self.logger.info(
			f"handle_message called with keys: {list(message.keys())}"
		)
		self.logger.info(f"request_id in message: {message.get('request_id')}")

		self._set_pending_llm_request(message)
		self.logger.info(
			f"Stored pending request with ID: {message.get('request_id')}"
		)

		manager = self.model_manager
		request_data = message.get("request_data", {})
		llm_request = request_data.get("llm_request")

		if self._request_cancelled(request_id):
			self._clear_pending_llm_request(request_id)
			return

		try:
			with self._queue_lock:
				with self._active_request_lock:
					if request_id in self._cancelled_request_ids:
						self._clear_pending_llm_request_locked(request_id)
						return
					begin_request = getattr(manager, "begin_request", None)
					if callable(begin_request):
						begin_request(request_id)
			result = manager.handle_request(message, {})
		except Exception as error:
			self._handle_llm_execution_error(message, request_id, error)
			return

		self._handle_llm_request_result(message, request_id, result)

	def _handle_llm_execution_error(
		self, message: Dict, request_id: str | None, error: Exception
	) -> None:
		"""Emit a terminal manager failure and finish this request's state."""
		self._clear_pending_llm_request(request_id)
		self.logger.exception(f"LLM request failed: {error}")
		self._emit_request_message(message, f"Error invoking LLM: {error}")
		self._queue_pending_unload_request()

	def _handle_llm_request_result(
		self, message: Dict, request_id: str | None, result: Dict | None
	) -> None:
		"""Resolve successful, retryable, and terminal manager responses."""
		if not result:
			return
		response_text = result.get("response", "")
		retry_after_download = bool(result.get("retry_after_download"))
		has_error = result.get("error") or (
			isinstance(response_text, str)
			and response_text.startswith("Error:")
		)
		if not has_error:
			self.logger.info(
				"Request completed successfully, clearing pending request"
			)
			self._clear_pending_llm_request(request_id)
		elif retry_after_download:
			if not self._handle_download_retry(message, request_id):
				return
		else:
			self._clear_pending_llm_request(request_id)
			self.logger.info(
				"Request failed with non-retryable error, clearing pending request"
			)
			self._emit_request_message(
				message, response_text or "Error invoking LLM", stringify=True
			)
		self._queue_pending_unload_request()

	def _handle_download_retry(self, message: Dict, request_id: str | None) -> bool:
		"""Retain a request for download or report that retry is no longer valid."""
		retry_state = self._mark_request_waiting_for_download(request_id, message)
		if retry_state == "cancelled":
			return False
		if retry_state == "exhausted":
			self.logger.error(
				"Model remained unavailable after a completed download; "
				"not retrying request %s again",
				request_id,
			)
			self._emit_request_message(
				message,
				"Error: the model remained unavailable after its download completed.",
				action=LLMActionType.CHAT,
				suppress_errors=False,
			)
			self._queue_pending_unload_request()
			return False
		self.logger.info(
			"Request is waiting for model readiness (%s); "
			"it will be requeued by the worker after load",
			retry_state,
		)
		self._emit_download_waiting_message(message)
		return True

	def _emit_download_waiting_message(self, message: Dict) -> None:
		"""Tell the matching caller its request waits for model download."""
		try:
			model_name = "the configured model"
			try:
				if self.model_manager:
					model_name = self.model_manager.model_name or model_name
			except Exception:
				pass
			self._emit_request_message(
				message,
				f"The LLM model ({model_name}) is not available and a "
				"download is in progress. Your request is queued and will run "
				"automatically once the model download completes.",
			)
		except Exception:
			pass

	def _emit_request_message(
		self,
		message: Dict,
		text: object,
		*,
		action: LLMActionType | None = None,
		stringify: bool = False,
		suppress_errors: bool = True,
	) -> None:
		"""Emit one system completion while preserving legacy error fallback."""
		def emit() -> None:
			"""Emit one system completion for this request."""
			request_id = message.get("request_id")
			resolved_action = action
			resolved_text = text
			if resolved_action is None:
				try:
					resolved_action = message.get("request_data", {}).get("action")
				except Exception:
					resolved_action = None
			if not isinstance(resolved_action, LLMActionType):
				resolved_action = LLMActionType.CHAT
			if stringify and not isinstance(resolved_text, str):
				resolved_text = str(resolved_text)
			response = LLMResponse(
				message=resolved_text,
				is_first_message=True,
				is_end_of_message=True,
				sequence_number=0,
				action=resolved_action,
				request_id=request_id,
				is_system_message=True,
			)
			self.emit_signal(
				SignalCode.LLM_TEXT_STREAMED_SIGNAL,
				{"response": response, "request_id": request_id},
			)

		if suppress_errors:
			try:
				emit()
			except Exception:
				pass
		else:
			emit()

	def _load_llm_thread(self, data: Optional[Dict] = None) -> None:
		"""Load the LLM in a separate background thread."""
		self._llm_thread = threading.Thread(
			target=self._load_llm,
			args=(data,),
		)
		self._llm_thread.start()

	def load(self) -> None:
		"""Load the LLM model synchronously."""
		self._load_llm()

	def _load_llm(self, data: Optional[Dict] = None) -> None:
		"""Load the LLM model and execute an optional callback."""
		data = data or {}
		try:
			manager = self.model_manager
		except Exception:
			manager = self._model_manager
		if manager is not None:
			manager.load()
			try:
				if manager.model_status.get(ModelType.LLM) == ModelStatus.LOADED:
					self._update_activity_timestamp()
			except Exception:
				pass
		callback = data.get("callback", None)
		if callback:
			callback(data)

	def unload(self, data: Optional[Dict] = None) -> None:
		"""Unload the LLM model and free its resources."""
		self.unload_llm(data)
