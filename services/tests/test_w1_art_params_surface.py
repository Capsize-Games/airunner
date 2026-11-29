"""Contract tests for the art full-params surface (W1-3)."""

from __future__ import annotations

import base64
import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import ValidationError

from airunner_services.api import server as server_module
from airunner_services.api.routes.art_contracts import GenerationRequest
from airunner_services.api.routes.art_validation_routes import (
    PngValidateRequest,
    validate_png_bytes,
)
from airunner_services.api.server import create_app


def _client(monkeypatch):
    monkeypatch.setenv("AIRUNNER_API_KEY", "")
    monkeypatch.setenv("AIRUNNER_INSECURE_NO_AUTH", "1")
    app = create_app(
        allowed_origins=["http://localhost"], enable_cors=False
    )
    monkeypatch.setattr(
        server_module, "is_loopback_request", lambda _c: True
    )
    return TestClient(app)


def _make_png(width: int = 16, height: int = 16) -> bytes:
    img = Image.new("RGB", (width, height), color="red")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def test_art_generate_full_params_happy() -> None:
    """Full params incl. checkpoint are accepted (additive)."""
    req = GenerationRequest(
        prompt="cat",
        negative_prompt="blurry",
        width=512,
        height=512,
        steps=9,
        cfg_scale=0.0,
        scheduler="Flow Match Euler",
        checkpoint="model-ckpt.safetensors",
    )
    assert req.checkpoint == "model-ckpt.safetensors"
    assert req.model == "model-ckpt.safetensors"
    assert req.negative_prompt == "blurry"
    assert req.width == 512
    assert req.scheduler == "Flow Match Euler"


def test_art_checkpoint_folds_into_model() -> None:
    """Checkpoint without model still sets model (additive field)."""
    req = GenerationRequest.model_validate(
        {"prompt": "hi", "checkpoint": "ckpt.safetensors"}
    )
    assert req.model == "ckpt.safetensors"
    # Explicit model wins over checkpoint.
    req2 = GenerationRequest.model_validate(
        {"prompt": "hi", "model": "m1", "checkpoint": "ckpt2"}
    )
    assert req2.model == "m1"
    assert req2.checkpoint == "ckpt2"


def test_art_generate_rejects_bad_width() -> None:
    """Width below min is a 422 (sad)."""
    with pytest.raises(ValidationError):
        GenerationRequest(prompt="x", width=1)


def test_art_generate_rejects_empty_prompt() -> None:
    """Empty prompt is a 422."""
    with pytest.raises(ValidationError):
        GenerationRequest(prompt="")


def test_png_validate_happy() -> None:
    """Valid PNG bytes pass with dimensions."""
    raw = _make_png(32, 48)
    result = validate_png_bytes(raw)
    assert result.valid is True
    assert result.format == "PNG"
    assert result.size_bytes == len(raw)
    assert result.width == 32
    assert result.height == 48
    assert result.error is None


def test_png_validate_bad_magic() -> None:
    """Non-PNG bytes fail closed (bad)."""
    result = validate_png_bytes(b"not a png")
    assert result.valid is False
    assert result.error == "bad_magic"


def test_png_validate_too_large() -> None:
    """Oversized PNG fails with too_large even with valid magic."""
    raw = _PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 100
    result = validate_png_bytes(raw, max_bytes=10)
    assert result.valid is False
    assert result.error == "too_large"


def test_png_validate_endpoint_happy(monkeypatch) -> None:
    """POST /png/validate returns valid for a real PNG."""
    client = _client(monkeypatch)
    raw = _make_png()
    b64 = base64.b64encode(raw).decode("ascii")
    resp = client.post(
        "/api/v1/art/png/validate", json={"image_b64": b64}
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["valid"] is True
    assert data["format"] == "PNG"


def test_png_validate_endpoint_bad_base64(monkeypatch) -> None:
    """Invalid base64 is reported as valid=false, not 500."""
    client = _client(monkeypatch)
    resp = client.post(
        "/api/v1/art/png/validate", json={"image_b64": "!!! not b64 !!!"}
    )
    assert resp.status_code == 200
    assert resp.json()["valid"] is False
    assert resp.json()["error"] == "bad_base64"


def test_png_validate_endpoint_rejects_missing(monkeypatch) -> None:
    """Missing image_b64 is a 422."""
    client = _client(monkeypatch)
    resp = client.post("/api/v1/art/png/validate", json={})
    assert resp.status_code == 422


def test_art_generate_auth_requires_loopback_or_key(
    monkeypatch, tmp_path
) -> None:
    """Non-loopback without key is 401 (auth consistent)."""
    import asyncio

    import httpx

    from airunner_services.api import loopback_token
    from airunner_services.database import reset_engine, setup_database

    monkeypatch.setattr(
        loopback_token, "loopback_token_path",
        lambda: tmp_path / "tok",
    )
    loopback_token._cache_loaded = False
    loopback_token._cached_token = None
    db_url = f"sqlite:///{tmp_path / 'db.sqlite'}"
    monkeypatch.setenv("AIRUNNER_DATABASE_URL", db_url)
    monkeypatch.setenv("AIRUNNER_API_KEY", "")
    monkeypatch.setenv("AIRUNNER_INSECURE_NO_AUTH", "0")
    monkeypatch.setenv("AIRUNNER_DISABLE_DB_SETUP_CACHE", "1")
    reset_engine()
    setup_database()
    # No Bearer, non-loopback host -> 401 (server middleware).
    app = create_app()
    transport = httpx.ASGITransport(app=app, client=("192.0.2.1", 1))

    async def _run():
        async with httpx.AsyncClient(
            transport=transport, base_url="http://x", timeout=10
        ) as c:
            return await c.get("/api/v1/art/models")

    resp = asyncio.run(_run())
    assert resp.status_code == 401
