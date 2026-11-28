"""Local fallback art unload mixin.

Extracted from ``local_fallback`` so the unload branching
stays readable on its own. Re-exported from ``local_fallback``
for the existing import surface.
"""

from __future__ import annotations

import os
from typing import Optional

from airunner_services.ipc.messages import (
    EnvelopeStatus,
    RequestEnvelope,
    ResponseEnvelope,
)


class LocalFallbackArtUnloadMixin:
    """Unload one art pipeline or component for the fallback client."""

    def _unload_model(self, request: RequestEnvelope) -> ResponseEnvelope:
        """Unload the current art pipeline or one supported component."""
        from airunner_common.contract_enums import ModelStatus, SignalCode

        component = self._art_component(request)
        component_response = self._unload_known_component(request, component)
        if component_response is not None:
            return component_response

        # Fast-path when nothing is loaded: emitting SD_UNLOAD_SIGNAL and
        # waiting 120s for an UNLOADED that never comes is what hung the
        # 60s HTTP client in the port-collision state.
        manager = self._art_model_manager(create=False)
        if manager is None or (
            not getattr(manager, "model_is_loaded", False)
            and getattr(manager, "_pipe", None) is None
        ):
            self._art_model_metadata = {}
            return ResponseEnvelope(
                request_id=request.request_id,
                status=EnvelopeStatus.SUCCEEDED,
                payload={"accepted": True, "model_status": "unloaded"},
            )

        self._art_model_metadata = {}

        try:
            unload_timeout = float(
                os.environ.get("AIRUNNER_ART_UNLOAD_TIMEOUT_SECONDS", "30")
            )
        except ValueError:
            unload_timeout = 30.0
        return self._unload_art_model_via_signal(
            request.request_id, unload_timeout
        )

    def _unload_known_component(self, request: RequestEnvelope, component: str) -> Optional[ResponseEnvelope]:
        """Unload one known non-pipeline component or return None."""
        if component == "rmbg":
            manager = self._rmbg_model_manager
            if manager is not None:
                manager.unload()
            return ResponseEnvelope(
                request_id=request.request_id,
                status=EnvelopeStatus.SUCCEEDED,
                payload={"accepted": True, "component": component},
            )
        if component == "safety_checker":
            return self._unload_safety_checker_component(request.request_id)
        return None

    def _unload_art_model_via_signal(self, request_id: str, unload_timeout: float) -> ResponseEnvelope:
        """Wait for one art unload through the model status signal."""
        from airunner_common.contract_enums import ModelStatus, SignalCode

        response = self._wait_for_model_status(
            request_id,
            emit_code=SignalCode.SD_UNLOAD_SIGNAL,
            emit_data={},
            success_statuses=(ModelStatus.UNLOADED,),
            timeout_code="art_unload_timeout",
            failure_code="art_unload_failed",
            action_name="Art unload",
            timeout_seconds=max(1.0, unload_timeout),
        )
        if response.status is not EnvelopeStatus.SUCCEEDED:
            return response
        payload = {"accepted": True}
        if response.payload is not None:
            payload.update(response.payload)
        return ResponseEnvelope(
            request_id=request_id,
            status=EnvelopeStatus.SUCCEEDED,
            payload=payload,
            metadata=response.metadata,
        )
