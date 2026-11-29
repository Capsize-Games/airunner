"""Pin the SidecarLLMStatusMixin split (issue #2483).

The status and backend-control mixin moved from ``sidecar_llm_client`` to
``sidecar_llm_status_mixin``. These tests lock the contract the split must
preserve: class identity, the import surface, MRO wiring, and the moved
methods' observable behavior.
"""

from __future__ import annotations

import threading

import pytest

import airunner_services.runtimes.sidecar_llm_client as client_module
from airunner_services.runtimes.contracts import RuntimeDescriptor
from airunner_services.runtimes.contracts import RuntimeHealthStatus
from airunner_services.runtimes.contracts import RuntimeKind
from airunner_services.runtimes.contracts import RuntimeMode
from airunner_services.runtimes.contracts import TransportKind
from airunner_services.runtimes.message_envelopes import load_message_types
from airunner_services.runtimes.sidecar_llm_client import (
    SidecarLLMClient,
    SidecarLLMStatusMixin,
)
from airunner_services.runtimes.sidecar_llm_status_mixin import (
    SidecarLLMStatusMixin as MixinFromNewModule,
)


def test_mixin_identity_and_reexport() -> None:
    """One class object, reachable from both the old and new module."""
    assert SidecarLLMStatusMixin is MixinFromNewModule
    assert client_module.SidecarLLMStatusMixin is MixinFromNewModule


def test_client_mro_still_includes_mixin() -> None:
    """SidecarLLMClient composition is unchanged by the move."""
    assert SidecarLLMStatusMixin in SidecarLLMClient.__mro__
    assert SidecarLLMClient.__mro__.index(SidecarLLMStatusMixin) == 1


class _FakeLauncher:
    """Launcher stub reporting a ready backend."""

    def health_status(self):
        return (RuntimeHealthStatus.READY, "up")


@pytest.fixture
def status_client() -> SidecarLLMClient:
    """Bare client instance with stubbed status dependencies."""
    client = SidecarLLMClient.__new__(SidecarLLMClient)
    client.descriptor = RuntimeDescriptor(
        runtime=RuntimeKind.LLM,
        provider="local",
        mode=RuntimeMode.SIDECAR,
        transport=TransportKind.HTTP,
        endpoint="http://127.0.0.1:1",
        supports_streaming=True,
        allows_model_control=True,
    )
    client._backend_unavailable = None
    client._settings = object()
    client._launcher = _FakeLauncher()
    client._metadata = lambda: {"endpoint": "http://127.0.0.1:1"}  # type: ignore[method-assign]
    client._active_requests = {}
    client._active_requests_lock = threading.RLock()
    client._bound_model_token = None
    client._bound_backend_identity = None
    return client


def test_healthcheck_reports_ready(status_client) -> None:
    """Healthy backend maps to a READY health value with metadata."""
    health = status_client.healthcheck()
    assert health.status == RuntimeHealthStatus.READY
    assert health.details == "up"
    assert health.metadata == {"endpoint": "http://127.0.0.1:1"}


def test_healthcheck_reports_backend_unavailable(status_client) -> None:
    """Backend-unavailable state maps to FAILED with truncated detail."""
    status_client._backend_unavailable = Exception("boom" + "x" * 300)
    health = status_client.healthcheck()
    assert health.status == RuntimeHealthStatus.FAILED
    assert health.details == ("boom" + "x" * 300)[:160]


def test_cancel_unknown_request_fails(status_client) -> None:
    """Cancelling an unknown ID returns the not-active failure envelope."""
    messages = load_message_types()
    result = status_client.cancel("missing")
    assert result.status == messages.EnvelopeStatus.FAILED
    assert result.error.code == "llm_request_not_active"


def test_close_raises_when_backend_busy(status_client) -> None:
    """close() surfaces the still-active backend as a RuntimeError."""
    status_client.stop_backend = lambda **_kw: False  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="still has active requests"):
        status_client.close()


def test_openai_request_rejects_unknown_endpoint(status_client) -> None:
    """Only the two native completion endpoints are proxied."""
    with pytest.raises(ValueError, match="Unsupported"):
        status_client.openai_request(
            "r1",
            {},
            runtime_profile=None,
            endpoint_path="/v1/models",
        )


def test_openai_request_routes_non_stream_to_invoke(status_client) -> None:
    """Non-stream payloads delegate to the invoke path unchanged."""
    seen = {}

    def _invoke(request_id, payload, **kwargs):
        seen.update({"id": request_id, "payload": payload, **kwargs})
        return {"ok": True}

    status_client._invoke_openai_request = _invoke  # type: ignore[method-assign]
    out = status_client.openai_request(
        "r2",
        {"messages": []},
        runtime_profile="default",
        endpoint_path="/v1/chat/completions",
    )
    assert out == {"ok": True}
    assert seen["id"] == "r2"
    assert seen["payload"] == {"messages": []}
    assert seen["runtime_profile"] == "default"


def test_current_binding_none_without_token(status_client) -> None:
    """No bound token means no current binding, without touching state."""
    assert (
        status_client.current_binding(
            None,
            model_path=None,
            model_id=None,
            n_ctx=None,
            n_gpu_layers=None,
        )
        is None
    )


def test_status_response_is_succeeded_envelope(status_client) -> None:
    """_status_response wraps the health value in a SUCCEEDED envelope."""
    messages = load_message_types()
    result = status_client._status_response("r3")
    assert result.status == messages.EnvelopeStatus.SUCCEEDED
    assert result.payload == {"status": "ready"}
    assert result.metadata == {"endpoint": "http://127.0.0.1:1"}
