"""Local fallback LLM loaded-model probe mixin.

Extracted from ``local_fallback`` so the worker-state probing
stays readable on its own. The mixin is re-exported from
``local_fallback`` for the existing import surface.
"""

from __future__ import annotations

import os
from typing import Any, Optional


def _resolve_served_model_id(model_path: str) -> str:
    """Resolve a known local model id from one loaded model path."""
    from airunner_services.llm.provider_config import LLMProviderConfig

    resolved = LLMProviderConfig.resolve_model_id(
        "local", os.path.basename(model_path)
    )
    return resolved or ""


class LocalFallbackLLMProbeMixin:
    """Probe reachable worker state for the fallback LLM client."""

    def _probe_loaded_model(self) -> dict[str, Any]:
        """Return the model the LLM worker currently has loaded."""
        provided = super()._probe_loaded_model()
        if provided:
            return provided
        return self._worker_loaded_model()

    def _worker_loaded_model(self) -> dict[str, Any]:
        """Build served-model metadata from real worker state."""
        model_path = self._current_worker_model_path()
        if not model_path:
            return {}
        metadata: dict[str, Any] = {}
        model_id = _resolve_served_model_id(model_path)
        if model_id:
            metadata["model_id"] = model_id
        metadata["model_path"] = model_path
        return metadata

    def _current_worker_model_path(self) -> str:
        """Read the loaded path without creating a worker/manager."""
        return self._reachable_worker_model_path() or ""

    def _reachable_worker_model_path(self) -> Optional[str]:
        """Return worker path, "" if none, None if unknown.

        None is no evidence; "" proves no model is loaded."""
        manager = self._reachable_model_manager()
        if manager is None:
            return None
        missing = object()
        try:
            model_path = getattr(manager, "_current_model_path", missing)
        except Exception:
            return None
        if model_path is missing:
            return None
        if model_path is None:
            return ""
        if isinstance(model_path, str):
            return model_path.strip()
        return None

    def _reachable_model_manager(self) -> Any:
        """Return the live model manager without creating one."""
        try:
            worker_manager = getattr(
                self._signal_source, "_worker_manager", None
            )
            if callable(worker_manager):
                worker_manager = worker_manager()
            worker = getattr(
                worker_manager, "_llm_generate_worker", None
            )
            return getattr(worker, "_model_manager", None)
        except Exception:
            return None

    def _revalidate_loaded_model(self) -> None:
        """Re-check the snapshot against reachable worker state."""
        if self._loaded_model_provider is not None:
            super()._revalidate_loaded_model()
            return
        if not self._loaded_model:
            return
        model_path = self._reachable_worker_model_path()
        if model_path is None:
            return
        if not model_path:
            self._mark_silently_unloaded()
            return
        if not self._snapshot_matches(model_path):
            self._loaded_model = self._worker_loaded_model()

    def _snapshot_matches(self, model_path: str) -> bool:
        """Return True when the snapshot names this model path."""
        snapshot_path = self._loaded_model.get("model_path")
        if isinstance(snapshot_path, str) and snapshot_path:
            return snapshot_path == model_path
        snapshot_id = self._loaded_model.get("model_id")
        if isinstance(snapshot_id, str) and snapshot_id:
            return snapshot_id == _resolve_served_model_id(model_path)
        return True
