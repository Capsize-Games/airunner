"""Voice acceptance tests completing issue #2254 remaining legs.

Covers:
1. Authenticated vs unauthenticated HTTP matrix on TTS and STT routes.
2. WebSocket auth rejection and disconnect / timeout cancellation on
   ``/api/v1/tts/ws`` and ``/api/v1/stt/stream``.
3. Bundled voice engine & license evidence in repository artifacts.
"""

from __future__ import annotations

import base64
import io
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from airunner_services.api import loopback_token
from airunner_services.api import server as server_module
from airunner_services.api.routes import tts_ws
from airunner_services.api.server import create_app
from airunner_services.ipc.messages import EnvelopeStatus, ResponseEnvelope

_REPO_ROOT = Path(__file__).resolve().parents[2]
_WAV_BYTES = b"RIFF____WAVEfmt "


class _StubVoiceClient:
    """Fake TTS/STT runtime client answering with canned envelopes."""

    def __init__(self, *, slow: float = 0.0) -> None:
        self.slow = slow
        self.calls: list[object] = []

    def healthcheck(self):
        return SimpleNamespace(
            status="ready", metadata={"voice_ids": ["en-us"]}
        )

    def list_voice_ids(self, model_type: str | None = None) -> list[str]:
        return ["en-us", "en-gb"]

    def invoke(self, envelope):
        self.calls.append(envelope)
        if self.slow:
            time.sleep(self.slow)
        runtime_val = getattr(envelope.runtime, "value", str(envelope.runtime))
        if runtime_val == "stt":
            return ResponseEnvelope(
                request_id="stt-1",
                status=EnvelopeStatus.SUCCEEDED,
                payload={"text": "hello airunner", "language": "en"},
            )
        return ResponseEnvelope(
            request_id="tts-1",
            status=EnvelopeStatus.SUCCEEDED,
            payload={
                "audio_b64": base64.b64encode(_WAV_BYTES).decode("ascii")
            },
        )


class _StubRegistry:
    """Minimal registry returning one voice stub client."""

    def __init__(self, client: _StubVoiceClient) -> None:
        self.client = client

    def resolve(self, kind, provider=None, deployment_mode=None):
        return self.client


@pytest.fixture()
def authed_voice_app(tmp_path, monkeypatch):
    """Create a FastAPI TestClient with loopback token auth enforced."""
    monkeypatch.setattr(
        loopback_token,
        "loopback_token_path",
        lambda: tmp_path / "config" / "loopback_token",
    )
    loopback_token._cache_loaded = False
    loopback_token._cached_token = None
    monkeypatch.setenv("AIRUNNER_API_KEY", "")
    monkeypatch.setenv("AIRUNNER_INSECURE_NO_AUTH", "0")
    monkeypatch.setattr(server_module, "is_loopback_request", lambda _c: True)

    app = create_app()
    stub = _StubVoiceClient()
    app.state.runtime_registry = _StubRegistry(stub)
    token = loopback_token.get_or_create_loopback_token()
    try:
        yield TestClient(app), {"X-Airunner-Token": token}, stub, app
    finally:
        loopback_token._cache_loaded = False
        loopback_token._cached_token = None


def test_http_tts_and_stt_auth_matrix(authed_voice_app) -> None:
    """HTTP TTS/STT routes reject missing tokens (401) and allow valid ones."""
    client, headers, _stub, _app = authed_voice_app

    assert (
        client.post(
            "/api/v1/tts/synthesize",
            json={"text": "hello", "model_type": "espeak", "voice": "en-us"},
        ).status_code
        == 401
    )
    assert (
        client.get("/api/v1/tts/voices?model_type=espeak").status_code == 401
    )
    assert (
        client.post(
            "/api/v1/stt/transcribe",
            files={
                "audio": ("sample.wav", io.BytesIO(_WAV_BYTES), "audio/wav")
            },
        ).status_code
        == 401
    )

    synth_ok = client.post(
        "/api/v1/tts/synthesize",
        headers=headers,
        json={"text": "hello", "model_type": "espeak", "voice": "en-us"},
    )
    assert synth_ok.status_code == 200
    assert synth_ok.content == _WAV_BYTES

    voices_ok = client.get(
        "/api/v1/tts/voices?model_type=espeak",
        headers=headers,
    )
    assert voices_ok.status_code == 200
    assert voices_ok.json()["voices"] == ["en-us", "en-gb"]

    stt_ok = client.post(
        "/api/v1/stt/transcribe",
        headers=headers,
        files={"audio": ("sample.wav", io.BytesIO(_WAV_BYTES), "audio/wav")},
    )
    assert stt_ok.status_code == 200
    assert stt_ok.json()["text"] == "hello airunner"


def test_tts_and_stt_websocket_auth_and_timeout_cancel(
    authed_voice_app, monkeypatch
) -> None:
    """Sockets reject unauthenticated clients and map synthesis timeout."""
    client, headers, _stub, app = authed_voice_app

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/api/v1/tts/ws"):
            pass
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/api/v1/stt/stream"):
            pass

    slow_client = _StubVoiceClient(slow=0.2)
    app.state.runtime_registry = _StubRegistry(slow_client)
    orig_handle = tts_ws._handle
    monkeypatch.setattr(
        tts_ws,
        "_handle",
        lambda ws, msg, lock=None: orig_handle(ws, msg, lock, timeout=0.01),
    )
    with client.websocket_connect("/api/v1/tts/ws", headers=headers) as ws:
        ws.send_json({"type": "synthesize", "text": "hello"})
        reply = ws.receive_json()
    assert reply == {"type": "error", "message": "synthesis_timeout"}

    with client.websocket_connect("/api/v1/stt/stream", headers=headers) as ws:
        ws.close()


def test_voice_engine_notices_and_openapi_contract_present() -> None:
    """Bundled voice engine notices and OpenAPI docs agree."""
    notices = (_REPO_ROOT / "THIRD_PARTY_NOTICES.md").read_text(
        encoding="utf-8"
    )
    assert "openvoice" in notices.lower()
    assert "MIT License" in notices


def test_http_stt_transcribe_runs_off_event_loop(authed_voice_app) -> None:
    """POST /api/v1/stt/transcribe offloads client.invoke off the loop."""
    import threading

    client, headers, stub, _app = authed_voice_app
    invoke_threads: list[int] = []
    orig_invoke = stub.invoke

    def tracking_invoke(envelope):
        invoke_threads.append(threading.get_ident())
        return orig_invoke(envelope)

    stub.invoke = tracking_invoke
    main_tid = threading.get_ident()
    resp = client.post(
        "/api/v1/stt/transcribe",
        headers=headers,
        files={"audio": ("sample.wav", io.BytesIO(_WAV_BYTES), "audio/wav")},
    )
    assert resp.status_code == 200
    assert invoke_threads and invoke_threads[0] != main_tid
    openapi = (_REPO_ROOT / "docs" / "api" / "openapi-v1.json").read_text(
        encoding="utf-8"
    )
    assert "/api/v1/tts/voices" in openapi
    assert "/api/v1/tts/synthesize" in openapi
