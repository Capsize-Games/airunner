"""Tests for airunner.art CORS/PNA, daemon origins, and mask_b64."""

from __future__ import annotations

import base64
import io
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import ValidationError

from airunner_services.api.routes import (
    art_generation_start_routes as start_routes,
)
from airunner_services.api.routes.art_contracts import GenerationRequest
from airunner_services.api.routes.art_job_requests import (
    build_art_payload,
    build_request_metadata,
)
from airunner_services.api.server import _resolve_allowed_origins, create_app
from airunner_services.content_safety import image_verdict, policy_data
from airunner_services.content_safety.image_verdict import ImageVerdict
from airunner_services.daemon import AIRunnerDaemon
from airunner_services.runtimes.daemon_config import DaemonConfig


def _png_b64(color: tuple[int, int, int] = (12, 34, 56)) -> str:
    """Return a tiny valid base64-encoded PNG image."""
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), color).save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _preflight(client: TestClient, origin: str, path: str = "/v1/models"):
    """Send a CORS + Private Network Access preflight OPTIONS request."""
    return client.options(
        path,
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": (
                "authorization, content-type, x-airunner-token"
            ),
            "Access-Control-Request-Private-Network": "true",
        },
    )


class TestAirunnerArtCorsAndPna:
    """Happy, sad, and bad CORS/PNA checks for airunner.art."""

    @pytest.mark.parametrize(
        "origin",
        ["https://airunner.art", "https://www.airunner.art"],
    )
    def test_airunner_art_origin_preflight_allows_cors_and_pna(
        self, origin: str
    ) -> None:
        app = create_app(enable_cors=True)
        resp = _preflight(TestClient(app), origin, "/api/v1/art/generate")
        assert resp.status_code == 200
        assert resp.headers.get("access-control-allow-origin") == origin
        assert (
            resp.headers.get("access-control-allow-private-network") == "true"
        )

    def test_unknown_third_party_origin_denied_cors_and_pna(self) -> None:
        app = create_app(enable_cors=True)
        resp = _preflight(TestClient(app), "https://evil.example")
        assert resp.status_code == 400
        assert resp.headers.get("access-control-allow-origin") is None

    def test_wildcard_origin_rejected_with_value_error(self) -> None:
        with pytest.raises(ValueError, match="wildcard CORS"):
            _resolve_allowed_origins(["*"])

    def test_daemon_passes_allowed_origins_preserving_defaults(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        captured: list[object] = []
        monkeypatch.setattr(
            "airunner_services.daemon.APIServer",
            lambda **kw: _FakeDaemonAPI(captured, kw),
        )
        cfg = DaemonConfig(tmp_path / "daemon.yaml")
        daemon = AIRunnerDaemon(cfg)
        daemon._start_api_server()
        cfg.config["server"]["allowed_origins"] = ["https://airunner.art"]
        daemon._start_api_server()
        assert captured == [None, ["https://airunner.art"]]


class _FakeDaemonAPI:
    """Minimal APIServer double capturing allowed_origins."""

    def __init__(self, captured: list[object], kwargs: dict) -> None:
        captured.append(kwargs.get("allowed_origins"))
        self.server_thread = None

    def start(self) -> None:
        return None

    def wait_until_started(self, timeout: float = 15.0) -> bool:
        del timeout
        return True


class TestMaskB64ContractAndPassthrough:
    """Happy, sad, and bad tests for optional mask_b64 inpainting."""

    def test_valid_mask_b64_accepted_and_passed_through(self) -> None:
        img_b64 = _png_b64((10, 20, 30))
        mask_b64 = _png_b64((255, 255, 255))
        req = GenerationRequest(
            prompt="paint a hat",
            pipeline="inpaint",
            image_b64=img_b64,
            mask_b64=mask_b64,
        )
        assert req.mask_b64 == mask_b64
        meta = build_request_metadata(req)
        assert meta["image_b64"] == img_b64
        assert meta["mask_b64"] == mask_b64
        payload = build_art_payload(req)
        assert payload["metadata"]["mask_b64"] == mask_b64

    def test_omitted_or_empty_mask_b64_backwards_compatible(self) -> None:
        req_omitted = GenerationRequest(prompt="a cat")
        assert req_omitted.mask_b64 is None
        assert "mask_b64" not in build_request_metadata(req_omitted)
        req_empty = GenerationRequest(prompt="a cat", mask_b64="")
        assert req_empty.mask_b64 == ""
        assert "mask_b64" not in build_request_metadata(req_empty)

    @pytest.mark.parametrize("bad_value", [123, ["a"], {"mask": "x"}, True])
    def test_non_string_mask_b64_rejected_by_pydantic(
        self, bad_value: object
    ) -> None:
        with pytest.raises(ValidationError):
            GenerationRequest(prompt="a cat", mask_b64=bad_value)

    def test_invalid_base64_and_oversized_mask_b64_rejected(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with pytest.raises(ValidationError, match="not valid base64"):
            GenerationRequest(prompt="a cat", mask_b64="!!!not-b64!!!")
        monkeypatch.setenv("AIRUNNER_ART_MAX_IMAGE_BYTES", "8")
        too_big = base64.b64encode(b"0" * 16).decode("ascii")
        with pytest.raises(ValidationError, match="exceeds the maximum"):
            GenerationRequest(prompt="a cat", mask_b64=too_big)

    def test_muse_provider_rejects_mask_b64(self) -> None:
        from fastapi import HTTPException

        req = GenerationRequest(
            prompt="a cat", provider="muse", mask_b64=_png_b64()
        )
        with pytest.raises(HTTPException) as exc:
            start_routes._reject_muse_incompatible(req)
        assert exc.value.status_code == 400
        assert "mask_b64" in exc.value.detail

    def test_generate_route_forwards_mask_b64(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        captured: list[GenerationRequest] = []
        client = _stub_generate_client(monkeypatch, captured)
        try:
            resp = client.post(
                "/api/v1/art/generate",
                json={
                    "prompt": "a calm landscape",
                    "pipeline": "inpaint",
                    "image_b64": _png_b64((10, 20, 30)),
                    "mask_b64": _png_b64((255, 255, 255)),
                },
            )
            assert resp.status_code == 200
            assert len(captured) == 1
            assert captured[0].mask_b64 is not None
        finally:
            image_verdict.set_evaluator(None)

    def test_generate_route_rejects_bad_mask_bytes_and_types(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        captured: list[GenerationRequest] = []
        client = _stub_generate_client(monkeypatch, captured)
        try:
            bad_b64 = base64.b64encode(b"not-an-image").decode("ascii")
            bad_resp = client.post(
                "/api/v1/art/generate",
                json={"prompt": "a calm landscape", "mask_b64": bad_b64},
            )
            assert bad_resp.status_code == 400
            assert "mask_b64" in bad_resp.json()["detail"]

            type_resp = client.post(
                "/api/v1/art/generate",
                json={"prompt": "a calm landscape", "mask_b64": 123},
            )
            assert type_resp.status_code == 422
            assert captured == []
        finally:
            image_verdict.set_evaluator(None)


class _StubTracker:
    """Minimal JobTracker double for route tests."""

    async def create_art_job(self, **_kw: object) -> str:
        return "job-mask-1"

    def bind_art_client(self, *_args: object) -> None:
        return None

    async def mark_art_job_running(self, _job_id: str) -> bool:
        return True

    def attach_art_task(self, *_args: object) -> None:
        return None

    async def finish_art_job(self, _job_id: str) -> None:
        return None


def _stub_generate_client(
    monkeypatch: pytest.MonkeyPatch,
    captured: list[GenerationRequest],
) -> TestClient:
    """Return a TestClient with generation side effects stubbed."""
    monkeypatch.setenv("AIRUNNER_INSECURE_NO_AUTH", "1")
    monkeypatch.setenv("AIRUNNER_CONTENT_POLICY_MODE", "disabled")
    policy_data.reset_cache()
    image_verdict.set_evaluator(
        lambda _imgs: ImageVerdict(allowed=True, reasons=())
    )

    async def _noop(*_args: object, **_kwargs: object) -> None:
        return None

    async def _capture_job(
        _tracker: object, _job_id: str, req: GenerationRequest, _client: object
    ) -> None:
        captured.append(req)

    monkeypatch.setattr(start_routes, "unload_llm_before_art", _noop)
    monkeypatch.setattr(
        start_routes, "require_runtime_registry", lambda _req: object()
    )
    monkeypatch.setattr(
        start_routes, "resolve_art_client", lambda _reg: object()
    )
    monkeypatch.setattr(
        start_routes, "resolve_generation_model", lambda _: None
    )
    monkeypatch.setattr(start_routes, "JobTracker", _StubTracker)
    monkeypatch.setattr(start_routes, "run_art_job", _capture_job)
    return TestClient(create_app(enable_cors=False))
