"""Local fallback TTS health reporting mixin.

Extracted from ``local_fallback`` so the healthcheck branching
stays readable on its own. Re-exported from ``local_fallback``
for the existing import surface.
"""

from __future__ import annotations

import os

from airunner_services.runtimes.contracts import (
    RuntimeHealth,
    RuntimeHealthStatus,
)
from airunner_services.runtimes.signal_runtime_client import (
    _model_status_value,
)
from airunner_services.runtimes.tts_capabilities import (
    OPENVOICE_DEFERRED_DETAILS,
    deferred_tts_metadata,
    is_deferred_tts_model_type,
)


class LocalFallbackTTSHealthMixin:
    """Health reporting for the fallback TTS client."""

    def healthcheck(self) -> RuntimeHealth:
        """Report loaded TTS identity without creating a worker or model."""
        health = super().healthcheck()
        if self._espeak_cli_ready:
            return self._espeak_health(health)
        worker = self._existing_tts_worker()
        status_getter = getattr(worker, "_current_tts_status", None)
        if worker is None or not callable(status_getter):
            return self._no_worker_health(health)
        return self._worker_health(health, worker, status_getter)

    def _espeak_health(self, health) -> RuntimeHealth:
        """Report the ready eSpeak CLI renderer identity."""
        return health.model_copy(
            update={
                "status": RuntimeHealthStatus.READY,
                "details": "eSpeak NG command-line renderer is ready",
                "metadata": {
                    **health.metadata,
                    "model_type": "espeak",
                    "model_id": "espeak-ng-cli",
                    "model_name": "eSpeak NG CLI",
                    "voice_ids": list(
                        self._espeak_cli_renderer.voice_ids or ()
                    ),
                },
            }
        )

    def _no_worker_health(self, health) -> RuntimeHealth:
        """Report an empty status, or the deferred notice when configured."""
        configured_model = os.environ.get("AIRUNNER_TTS_MODEL_TYPE")
        if is_deferred_tts_model_type(configured_model):
            metadata = {
                **health.metadata,
                **deferred_tts_metadata(configured_model),
            }
            return health.model_copy(
                update={
                    "status": RuntimeHealthStatus.FAILED,
                    "details": OPENVOICE_DEFERRED_DETAILS,
                    "metadata": metadata,
                }
            )
        return health

    def _worker_health(self, health, worker, status_getter) -> RuntimeHealth:
        """Map one worker's live model status onto runtime health."""
        from airunner_common.contract_enums import ModelStatus

        model_status = status_getter()
        status_map = {
            ModelStatus.LOADING: RuntimeHealthStatus.STARTING,
            ModelStatus.LOADED: RuntimeHealthStatus.READY,
            ModelStatus.READY: RuntimeHealthStatus.READY,
            ModelStatus.FAILED: RuntimeHealthStatus.FAILED,
            ModelStatus.UNLOADED: RuntimeHealthStatus.STOPPED,
        }
        runtime_status = status_map.get(model_status)
        if runtime_status is None:
            return health

        metadata = dict(health.metadata)
        metadata["model_status"] = _model_status_value(model_status)
        model_resolver = getattr(worker, "_active_tts_model", None)
        try:
            model_type = model_resolver() if callable(model_resolver) else None
        except Exception:
            model_type = None
        normalized_model = str(
            getattr(model_type, "value", model_type) or ""
        ).strip().lower().split(".")[-1]
        if normalized_model:
            metadata["model_type"] = normalized_model
        if is_deferred_tts_model_type(normalized_model):
            metadata.update(deferred_tts_metadata(normalized_model))
            return health.model_copy(
                update={
                    "status": RuntimeHealthStatus.FAILED,
                    "details": OPENVOICE_DEFERRED_DETAILS,
                    "metadata": metadata,
                }
            )
        if (
            runtime_status is RuntimeHealthStatus.READY
            and normalized_model == "openvoice"
        ):
            metadata["voice_ids"] = ["default"]
        else:
            metadata.pop("voice_ids", None)
        return health.model_copy(
            update={"status": runtime_status, "metadata": metadata}
        )
