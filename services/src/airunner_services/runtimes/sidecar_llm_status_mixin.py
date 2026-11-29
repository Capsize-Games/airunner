"""Status and backend-control mixin for the sidecar LLM client.

Extracted from ``sidecar_llm_client`` (issue #2483) so the sidecar client's
status/load-control responsibility lives in one module. ``SidecarLLMClient``
still inherits :class:`SidecarLLMStatusMixin` from here; this module is the
only definition of the mixin and the original module re-exports it.
"""

from __future__ import annotations

from typing import Any, Optional

from airunner_services.runtimes.contracts import RuntimeHealth
from airunner_services.runtimes.contracts import RuntimeHealthStatus
from airunner_services.runtimes.message_envelopes import load_message_types


class SidecarLLMStatusMixin:
    """Status and load controls for the sidecar LLM client."""

    def healthcheck(self) -> RuntimeHealth:
        """Return the health of the managed llama.cpp runtime."""
        if self._backend_unavailable is not None:
            return RuntimeHealth(
                descriptor=self.descriptor,
                status=RuntimeHealthStatus.FAILED,
                details=str(self._backend_unavailable)[:160],
                metadata=self._metadata(),
            )
        status, details = self._launcher.health_status()
        return RuntimeHealth(
            descriptor=self.descriptor,
            status=status,
            details=details,
            metadata=self._metadata(),
        )

    def cancel(self, request_id: str) -> Any:
        """Cancel only the matching active invocation or stream."""
        messages = load_message_types()
        with self._active_requests_lock:
            record = self._active_requests.get(request_id)
            if record is not None:
                record.cancelled.set()
                response = record.response
        if record is None:
            return messages.ResponseEnvelope(
                request_id=request_id,
                status=messages.EnvelopeStatus.FAILED,
                error=messages.ErrorEnvelope(
                    code="llm_request_not_active",
                    message="No active request matches this ID",
                    retryable=False,
                ),
            )
        if response is not None:
            self._interrupt_response(response)
        return messages.ResponseEnvelope(
            request_id=request_id,
            status=messages.EnvelopeStatus.CANCELLED,
            metadata={"request_scoped": True},
        )

    def close(self) -> None:
        """Release the shared process through centralized lease admission."""
        if not self.stop_backend():
            raise RuntimeError(
                "The shared LLM backend still has active requests"
            )

    def start_backend(
        self,
        runtime_profile: Optional[str],
        *,
        model_path: Optional[str] = None,
        model_id: Optional[str] = None,
        n_ctx: Optional[int] = None,
        n_gpu_layers: Optional[int] = None,
        timeout_seconds: float = 120.0,
    ) -> str:
        """Bind and load one selected model, returning its request lease token."""
        selection = self._model_selection(
            model_path=model_path,
            model_id=model_id,
            n_ctx=n_ctx,
            n_gpu_layers=n_gpu_layers,
        )
        self._acquire_control_action(wait_for_idle=True, timeout_seconds=timeout_seconds)
        try:
            with self._launcher_lock:
                previous_identity = self._bound_backend_identity
                self._prepare_launcher(
                    runtime_profile,
                    selected_model=selection,
                )
                self._validate_selected_model(
                    self._settings,
                    selection,
                    runtime_profile,
                )
                identity = self._backend_identity(
                    self._settings, selection, runtime_profile
                )
                if (
                    previous_identity is not None
                    and identity != previous_identity
                ):
                    # Settings equality misses replacement of a GGUF at the same path.
                    self._launcher.stop()
                self._launcher.start()
                if (
                    self._backend_identity(
                        self._settings, selection, runtime_profile
                    )
                    != identity
                ):
                    self._launcher.stop()
                    raise RuntimeError(
                        "The selected GGUF file changed while the backend was loading"
                    )
                return self._set_backend_binding(identity, selection)
        finally:
            self._end_control_action()

    def current_binding(
        self,
        runtime_profile: Optional[str],
        *,
        model_path: Optional[str],
        model_id: Optional[str],
        n_ctx: Optional[int],
        n_gpu_layers: Optional[int],
    ) -> Optional[str]:
        """Return a ready matching backend token without changing its state."""
        selection = self._model_selection(
            model_path=model_path,
            model_id=model_id,
            n_ctx=n_ctx,
            n_gpu_layers=n_gpu_layers,
        )
        with self._active_requests_lock:
            token = self._bound_model_token
            identity = self._bound_backend_identity
            settings = self._settings
            launcher = self._launcher
        if token is None or identity is None:
            return None
        try:
            self._validate_selected_model(settings, selection, runtime_profile)
            expected_identity = self._backend_identity(
                settings, selection, runtime_profile
            )
        except (OSError, RuntimeError, ValueError):
            return None
        if identity != expected_identity:
            return None
        health_status = getattr(launcher, "health_status", None)
        if not callable(health_status):
            return None
        try:
            status, _details = health_status()
        except Exception:
            return None
        if getattr(status, "value", status) != "ready":
            return None
        with self._active_requests_lock:
            if (
                self._bound_model_token != token
                or self._bound_backend_identity != identity
                or self._launcher is not launcher
            ):
                return None
        return token

    def stop_backend(
        self,
        *,
        expected_binding: Optional[str] = None,
        timeout_seconds: float = 120.0,
    ) -> bool:
        """Unload the shared backend after current request leases drain."""
        # Stale proxies no longer own this backend, so they must not wait for
        # unrelated active request leases before returning a no-op.
        if expected_binding is not None:
            with self._active_requests_lock:
                if expected_binding != self._bound_model_token:
                    return True
        try:
            self._acquire_control_action(
                wait_for_idle=True,
                timeout_seconds=timeout_seconds,
            )
        except RuntimeError:
            return False
        try:
            with self._launcher_lock:
                if (
                    expected_binding is not None
                    and expected_binding != self._bound_model_token
                ):
                    # A stale adapter no longer owns the currently loaded model.
                    return True
                self._launcher.stop()
                self._clear_backend_binding()
            return True
        finally:
            self._end_control_action()

    def openai_request(
        self,
        request_id: str,
        payload: dict[str, Any],
        *,
        runtime_profile: Optional[str],
        endpoint_path: str,
        expected_binding: Optional[str] = None,
    ) -> Any:
        """Proxy one native-model API request through this leased backend."""
        if endpoint_path not in {"/v1/chat/completions", "/v1/completions"}:
            raise ValueError("Unsupported llama-server completion endpoint")
        if payload.get("stream") is True:
            return self._stream_openai_request(
                request_id,
                payload,
                runtime_profile=runtime_profile,
                endpoint_path=endpoint_path,
                expected_binding=expected_binding,
            )
        return self._invoke_openai_request(
            request_id,
            payload,
            runtime_profile=runtime_profile,
            endpoint_path=endpoint_path,
            expected_binding=expected_binding,
        )

    def _status_response(self, request_id: str) -> Any:
        """Return a neutral status envelope for runtime control callers."""
        messages = load_message_types()
        health = self.healthcheck()
        return messages.ResponseEnvelope(
            request_id=request_id,
            status=messages.EnvelopeStatus.SUCCEEDED,
            payload={"status": health.status.value},
            metadata=health.metadata,
        )
