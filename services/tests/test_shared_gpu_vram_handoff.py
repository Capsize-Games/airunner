"""Regression tests for sidecar LLM health and art-before-LLM VRAM handoff."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from airunner_common.contract_enums import ModelStatus
from airunner_services.api.routes.art_runtime_llm import unload_llm_before_art
from airunner_services.api.routes.daemon_runtime_health import health_fields
from airunner_services.ipc.messages import (
    EnvelopeStatus,
    ResponseEnvelope,
)
from airunner_services.runtimes.contracts import (
    RuntimeAction,
    RuntimeDescriptor,
    RuntimeHealth,
    RuntimeHealthStatus,
    RuntimeKind,
    RuntimeMode,
)
from airunner_services.runtimes.registry import RuntimeRegistry, RuntimeRoute


class _FakeSidecarLLMClient:
    """Minimal sidecar LLM client double for VRAM handoff tests."""

    def __init__(self, *, ready: bool = True, fail_unload: bool = False):
        self.descriptor = RuntimeDescriptor(
            runtime=RuntimeKind.LLM,
            provider="local",
            mode=RuntimeMode.SIDECAR,
            transport="http",
            allows_model_control=True,
        )
        self._ready = ready
        self._fail_unload = fail_unload
        self.unload_calls = 0

    def healthcheck(self) -> RuntimeHealth:
        status = (
            RuntimeHealthStatus.READY
            if self._ready
            else RuntimeHealthStatus.STOPPED
        )
        return RuntimeHealth(
            descriptor=self.descriptor,
            status=status,
            details="ready" if self._ready else "not loaded",
        )

    def invoke(self, envelope):
        assert envelope.action is RuntimeAction.UNLOAD_MODEL
        self.unload_calls += 1
        if self._fail_unload:
            return ResponseEnvelope(
                request_id=envelope.request_id,
                status=EnvelopeStatus.FAILED,
                error={"code": "llm_runtime_busy", "message": "busy"},
            )
        self._ready = False
        return ResponseEnvelope(
            request_id=envelope.request_id,
            status=EnvelopeStatus.SUCCEEDED,
            payload={"model_status": "unloaded"},
        )


def test_sidecar_llm_health_not_overridden_by_unloaded_worker() -> None:
    """RAG creating LLMGenerateWorker must not mark sidecar LLM stopped."""
    client = _FakeSidecarLLMClient(ready=True)
    lifecycle = SimpleNamespace(
        current_llm_model_status=lambda: ModelStatus.UNLOADED
    )
    req = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(lifecycle_service=lifecycle))
    )
    status, details, _meta = health_fields(req, client, loaded=False)
    assert status == RuntimeHealthStatus.READY.value
    assert details == "ready"


def test_unload_llm_before_art_unloads_active_sidecar_llm() -> None:
    """Art requests must unload an active registered sidecar LLM first."""
    client = _FakeSidecarLLMClient(ready=True)
    registry = RuntimeRegistry()
    registry.register(RuntimeRoute(RuntimeKind.LLM, provider="local"), client)
    registry.register(
        RuntimeRoute(
            RuntimeKind.LLM,
            provider="local",
            deployment_mode=RuntimeMode.SIDECAR.value,
        ),
        client,
    )
    req = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                runtime_registry=registry, lifecycle_service=None
            )
        )
    )
    asyncio.run(unload_llm_before_art(req, source="art_generate"))
    assert client.unload_calls == 1
    assert client.healthcheck().status is RuntimeHealthStatus.STOPPED


def test_unload_llm_before_art_raises_503_when_sidecar_unload_fails() -> None:
    """A busy/failing sidecar LLM unload must fail closed with HTTP 503."""
    client = _FakeSidecarLLMClient(ready=True, fail_unload=True)
    registry = RuntimeRegistry()
    registry.register(RuntimeRoute(RuntimeKind.LLM, provider="local"), client)
    req = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                runtime_registry=registry, lifecycle_service=None
            )
        )
    )
    with pytest.raises(HTTPException) as exc:
        asyncio.run(unload_llm_before_art(req, source="art_generate"))
    assert exc.value.status_code == 503


def test_handle_generate_signal_resets_state_after_oom_error() -> None:
    """An OOM in _generate must reset _current_state so later jobs run."""
    from airunner_services.art.managers.stablediffusion.mixins import (
        sd_image_generation_mixin as mod,
    )

    HandlerState = mod.HandlerState

    class _DummySDManager(mod.SDImageGenerationMixin):
        def __init__(self) -> None:
            self._current_state = HandlerState.READY
            self.scheduler_name = "Flow Match Euler"
            self.logger = SimpleNamespace(
                debug=lambda *a: None, info=lambda *a: None
            )
            self.calls = 0

        def _load_scheduler(self, _name: str) -> None:
            return None

        def _clear_cached_properties(self) -> None:
            return None

        def handle_requested_action(self) -> None:
            return None

        def _generate(self) -> None:
            self.calls += 1
            self._current_state = HandlerState.GENERATING
            if self.calls == 1:
                raise RuntimeError("CUDA out of memory")

    mgr = _DummySDManager()
    req = SimpleNamespace(scheduler="Flow Match Euler")
    with pytest.raises(RuntimeError, match="CUDA out of memory"):
        mgr.handle_generate_signal({"image_request": req})
    assert mgr._current_state is HandlerState.READY
    assert mgr.image_request is None
    mgr.handle_generate_signal({"image_request": req})
    assert mgr.calls == 2
    assert mgr._current_state is HandlerState.READY


def test_sidecar_art_submit_job_forwards_img2img_fields() -> None:
    """SidecarArtClient._submit_job must forward img2img metadata fields."""
    from airunner_services.runtimes.art_daemon_runtime_settings import (
        resolve_art_daemon_runtime_settings,
    )
    from airunner_services.runtimes.contracts import ArtInvocationRequest
    from airunner_services.runtimes.sidecar_art_client import SidecarArtClient

    captured: list[dict] = []
    client = object.__new__(SidecarArtClient)
    client._settings = resolve_art_daemon_runtime_settings()

    def fake_request(method: str, path: str, json_payload=None, **_kw):
        assert method == "POST" and path == "/generate"
        captured.append(dict(json_payload or {}))
        return {"job_id": "img2img-job-1"}

    client._request = fake_request
    inv = ArtInvocationRequest(
        prompt="oil painting version",
        metadata={
            "pipeline": "img2img",
            "strength": 0.65,
            "image_b64": "ZmFrZQ==",
            "skip_auto_export": True,
        },
    )
    assert client._submit_job(inv) == "img2img-job-1"
    assert captured[0]["pipeline"] == "img2img"
    assert captured[0]["strength"] == 0.65
    assert captured[0]["image_b64"] == "ZmFrZQ=="
    assert captured[0]["skip_auto_export"] is True
