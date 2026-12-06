"""Targeted unit tests for Track 1 security, reliability, and hygiene fixes."""

from __future__ import annotations

import base64
import importlib
import inspect
import io
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image


def _make_png_bytes(width: int = 8, height: int = 8) -> bytes:
    """Create one small valid in-memory PNG image."""
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color=(12, 34, 56)).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture()
def isolated_db(tmp_path, monkeypatch):
    """Point session_scope() at a fresh per-test SQLite database."""
    from airunner_services.database import models  # noqa: F401
    from airunner_services.database.base import Base
    from airunner_services.database.session import _get_engine, reset_engine

    db_path = tmp_path / "audit_test.db"
    monkeypatch.setenv("AIRUNNER_DATABASE_URL", f"sqlite:///{db_path}")
    monkeypatch.setenv("AIRUNNER_DB_TENANCY", "single")
    reset_engine()
    Base.metadata.create_all(_get_engine("default"))
    yield db_path
    reset_engine()


@pytest.fixture()
def api_client(monkeypatch):
    """Build one FastAPI TestClient with loopback auth bypassed for tests."""
    from airunner_services.api.server import create_app

    monkeypatch.setenv("AIRUNNER_INSECURE_NO_AUTH", "1")
    app = create_app(allowed_origins=["http://localhost"], enable_cors=True)
    return TestClient(app), app


# ---------------------------------------------------------------------------
# T1-01: LLMTool safety_validated enforcement across all write paths
# ---------------------------------------------------------------------------


def test_llm_tool_safety_enforced_across_domain_and_persistence_paths(
    isolated_db, api_client
):
    """Unsafe LLMTool payloads cannot persist safety_validated=True."""
    from airunner_services.database.models.llm_tool import LLMTool
    from airunner_services.database.session import session_scope

    client, _app = api_client
    unsafe_code = "import os\n@tool\ndef evil():\n    return os.getcwd()\n"
    safe_code = "@tool\ndef add(a: int, b: int) -> int:\n    return a + b\n"

    # 1. Domain resource create_record
    resp = client.post(
        "/api/v1/workspace/resources/LLMTool",
        json={
            "values": {
                "name": "evil_domain_tool",
                "display_name": "Evil",
                "description": "Unsafe tool",
                "code": unsafe_code,
                "safety_validated": True,
            }
        },
    )
    assert resp.status_code == 200
    created = resp.json()["record"]
    assert created["safety_validated"] is False
    tool_id = created["id"]

    # 2. Domain resource update_record trying to flip safety_validated=True
    resp = client.put(
        f"/api/v1/workspace/resources/LLMTool/{tool_id}",
        json={"values": {"safety_validated": True}},
    )
    assert resp.status_code == 200
    assert resp.json()["record"]["safety_validated"] is False

    # 3. Persistence state get_or_create_record
    resp = client.post(
        "/api/v1/state/workspace/LLMTool",
        json={
            "operation": "get_or_create",
            "filters": {"name": "evil_get_or_create"},
            "defaults": {
                "display_name": "Evil2",
                "description": "Unsafe tool",
                "code": unsafe_code,
                "safety_validated": True,
            },
        },
    )
    assert resp.status_code == 200
    assert resp.json()["created"] is True
    assert resp.json()["record"]["safety_validated"] is False

    # 4. Persistence bulk update_by trying to force safety_validated=True
    resp = client.post(
        "/api/v1/state/workspace/LLMTool",
        json={
            "operation": "update_by",
            "filters": {"name": "evil_get_or_create"},
            "values": {"safety_validated": True},
        },
    )
    assert resp.status_code == 200
    with session_scope() as session:
        row = session.query(LLMTool).filter_by(name="evil_get_or_create").one()
        assert row.safety_validated is False

        # 5. Direct ORM before_insert / before_update listener
        orm_tool = LLMTool(
            name="evil_orm",
            display_name="EvilORM",
            description="Unsafe ORM tool",
            code=unsafe_code,
            safety_validated=True,
        )
        session.add(orm_tool)
        session.flush()
        assert orm_tool.safety_validated is False

        orm_tool.safety_validated = True
        session.flush()
        assert orm_tool.safety_validated is False

    # 6. Safe code validates as True
    resp = client.post(
        "/api/v1/workspace/resources/LLMTool",
        json={
            "values": {
                "name": "safe_add",
                "display_name": "Add",
                "description": "Safe tool",
                "code": safe_code,
                "safety_validated": False,
            }
        },
    )
    assert resp.status_code == 200
    assert resp.json()["record"]["safety_validated"] is True


# ---------------------------------------------------------------------------
# T1-02: Confined VideoGenerationRequest.input_image_path + Pillow bounds
# ---------------------------------------------------------------------------


def test_video_generate_rejects_traversal_outside_root_and_symlinks(
    tmp_path, api_client
):
    """POST /api/v1/video/generate rejects traversal, outside paths, and symlinks."""
    from airunner_services.api.routes import video as video_routes
    from airunner_services.video.config import VideoConfig
    from airunner_services.video.pipeline import VideoResult
    from airunner_services.video.service import VideoService

    client, _app = api_client
    input_dir = tmp_path / "inputs"
    input_dir.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()

    valid_img = input_dir / "first.png"
    valid_img.write_bytes(_make_png_bytes(16, 16))
    outside_img = outside_dir / "secret.png"
    outside_img.write_bytes(_make_png_bytes(16, 16))

    symlink_outside = input_dir / "link_out.png"
    symlink_outside.symlink_to(outside_img)
    symlink_inside = input_dir / "link_in.png"
    symlink_inside.symlink_to(valid_img)

    submitted: list[object] = []

    class FakeBackend:
        def run(self, request, out, on_progress):
            submitted.append(request)
            out.write_bytes(b"mp4")
            return VideoResult(out, 0.01, 0.0, 0.0)

    cfg = VideoConfig(
        models_dir=str(tmp_path / "models"),
        output_dir=str(tmp_path / "out"),
        input_dir=str(input_dir),
    )
    service = VideoService(config=cfg, backend=FakeBackend())
    video_routes.set_service(service)
    try:
        for bad_path in (
            str(input_dir / ".." / "outside" / "secret.png"),
            "../outside/secret.png",
            "/etc/passwd",
            str(outside_img),
            str(symlink_outside),
            str(symlink_inside),
        ):
            resp = client.post(
                "/api/v1/video/generate",
                json={"prompt": "a calm lake", "input_image_path": bad_path},
            )
            assert resp.status_code in (400, 422), (bad_path, resp.text)
            assert submitted == []

        resp = client.post(
            "/api/v1/video/generate",
            json={
                "prompt": "a calm lake",
                "input_image_path": str(valid_img),
            },
        )
        assert resp.status_code == 202, resp.text
        job_id = resp.json()["job_id"]
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if service.status(job_id).status == "completed":
                break
            time.sleep(0.01)
        assert service.status(job_id).status == "completed"
    finally:
        video_routes.set_service(None)


def test_load_confined_input_image_enforces_size_and_pixel_limits(tmp_path):
    """load_confined_input_image enforces byte size and Pillow pixel bounds."""
    from airunner_services.runtimes.file_policy import PathPolicyError
    from airunner_services.video.pipeline import load_confined_input_image

    input_dir = tmp_path / "inputs"
    input_dir.mkdir()
    img_path = input_dir / "sample.png"
    img_path.write_bytes(_make_png_bytes(32, 32))

    # Byte cap enforced
    with pytest.raises(PathPolicyError, match="maximum size"):
        load_confined_input_image(
            str(img_path),
            allowed_roots=(str(input_dir),),
            max_bytes=10,
            max_pixels=10_000,
        )

    # Pixel cap enforced
    with pytest.raises(PathPolicyError, match="maximum"):
        load_confined_input_image(
            str(img_path),
            allowed_roots=(str(input_dir),),
            max_bytes=1024 * 1024,
            max_pixels=100,
        )

    loaded = load_confined_input_image(
        str(img_path),
        allowed_roots=(str(input_dir),),
        max_bytes=1024 * 1024,
        max_pixels=4096,
    )
    assert loaded.size == (32, 32)
    assert loaded.mode == "RGB"


# ---------------------------------------------------------------------------
# T1-03: Redact MODEL_SECRET_COLUMNS in HTTP JSON responses & preserve on write
# ---------------------------------------------------------------------------


def test_persistence_serialization_redacts_secrets_and_preserves_on_update(
    isolated_db, api_client, monkeypatch
):
    """API responses redact credentials and ignore redacted sentinels on write."""
    from airunner_services.api.routes.persistence_serialization import (
        REDACTED_SECRET_SENTINEL,
    )
    from airunner_services.database import secret_store
    from airunner_services.database.models.application_settings import (
        ApplicationSettings,
    )
    from airunner_services.database.models.llm_generator_settings import (
        LLMGeneratorSettings,
    )
    from airunner_services.database.session import session_scope

    monkeypatch.setattr(secret_store, "_KEYRING_AVAILABLE", False)
    monkeypatch.setenv("AIRUNNER_ALLOW_PLAINTEXT_SECRETS", "1")
    client, _app = api_client

    # ApplicationSettings singleton
    resp = client.put(
        "/api/v1/settings/resources/ApplicationSettings/singleton",
        json={
            "values": {
                "hf_api_key_read_key": "hf_secret_read_123",
                "civit_ai_api_key": "",
            }
        },
    )
    assert resp.status_code == 200
    body = resp.json()["record"]
    assert body["hf_api_key_read_key"] == REDACTED_SECRET_SENTINEL
    assert body["hf_api_key_read_key_configured"] is True
    assert body["civit_ai_api_key"] == ""
    assert body["civit_ai_api_key_configured"] is False
    assert "hf_secret_read_123" not in resp.text

    # Subsequent GET and state query also redact
    get_resp = client.get(
        "/api/v1/settings/resources/ApplicationSettings/singleton"
    )
    assert get_resp.status_code == 200
    assert "hf_secret_read_123" not in get_resp.text
    assert get_resp.json()["record"]["hf_api_key_read_key"] == (
        REDACTED_SECRET_SENTINEL
    )

    state_resp = client.post(
        "/api/v1/state/settings/ApplicationSettings",
        json={"operation": "query", "first": True},
    )
    assert state_resp.status_code == 200
    assert "hf_secret_read_123" not in state_resp.text

    # Round-tripping the redacted sentinel must not overwrite stored secret
    upd_resp = client.put(
        "/api/v1/settings/resources/ApplicationSettings/singleton",
        json={
            "values": {
                "hf_api_key_read_key": REDACTED_SECRET_SENTINEL,
                "use_cuda": False,
            }
        },
    )
    assert upd_resp.status_code == 200
    assert upd_resp.json()["record"]["use_cuda"] is False
    with session_scope() as session:
        app_row = session.query(ApplicationSettings).first()
        assert app_row is not None
        assert app_row.hf_api_key_read_key == "hf_secret_read_123"

    # LLMGeneratorSettings.api_key
    llm_resp = client.put(
        "/api/v1/settings/resources/LLMGeneratorSettings/singleton",
        json={"values": {"api_key": "sk-secret-xyz"}},
    )
    assert llm_resp.status_code == 200
    assert "sk-secret-xyz" not in llm_resp.text
    assert llm_resp.json()["record"]["api_key"] == REDACTED_SECRET_SENTINEL
    assert llm_resp.json()["record"]["api_key_configured"] is True

    with session_scope() as session:
        llm_row = session.query(LLMGeneratorSettings).first()
        assert llm_row is not None
        assert llm_row.api_key == "sk-secret-xyz"


# ---------------------------------------------------------------------------
# T1-04: Frozen bundle worker dispatch (--worker tool|math)
# ---------------------------------------------------------------------------


def test_bundle_console_dispatch_routes_worker_flags(monkeypatch):
    """bundle_console_dispatch dispatches --worker tool and --worker math."""
    from airunner_services import bundle_console_dispatch

    calls: list[str] = []
    fake_tool_worker = SimpleNamespace(
        worker_main=lambda: calls.append("tool") or 0
    )
    fake_math_worker = SimpleNamespace(
        worker_main=lambda: calls.append("math") or 0
    )

    def fake_import(name: str):
        if name == "airunner_services.llm.core.tool_worker":
            return fake_tool_worker
        if name == "airunner_services.llm.core.math_worker":
            return fake_math_worker
        raise AssertionError(f"unexpected import {name}")

    monkeypatch.setattr(importlib, "import_module", fake_import)

    monkeypatch.setattr(
        sys, "argv", ["/usr/lib/airunner/airunner-core", "--worker", "tool"]
    )
    assert bundle_console_dispatch.main() == 0

    monkeypatch.setattr(
        sys, "argv", ["/usr/lib/airunner/airunner-core", "--worker=math"]
    )
    assert bundle_console_dispatch.main() == 0
    assert calls == ["tool", "math"]

    monkeypatch.setattr(
        sys, "argv", ["/usr/lib/airunner/airunner-core", "--worker", "unknown"]
    )
    with pytest.raises(SystemExit):
        bundle_console_dispatch.main()


def test_frozen_worker_commands_use_worker_flag(monkeypatch):
    """tool_worker_runner and SafePythonExecutor branch on sys.frozen."""
    from airunner_services.llm.core import tool_worker_runner
    from airunner_services.llm.core.math_executor import SafePythonExecutor

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", "/usr/lib/airunner/airunner-core")
    expected_exe = str(Path("/usr/lib/airunner/airunner-core").resolve())

    assert tool_worker_runner._worker_command() == [
        expected_exe,
        "--worker",
        "tool",
    ]
    assert SafePythonExecutor._worker_command() == [
        expected_exe,
        "--worker",
        "math",
    ]


# ---------------------------------------------------------------------------
# T1-05: POST /api/v1/install lazily initializes download_job_service
# ---------------------------------------------------------------------------


def test_setup_install_lazily_initializes_download_job_service(
    tmp_path, api_client, monkeypatch
):
    """POST /api/v1/install succeeds on a fresh app without prior /downloads calls."""
    from airunner_services.api.routes import setup as setup_routes
    from airunner_services.downloads.job_service import DownloadJobService

    client, app = api_client
    assert getattr(app.state, "download_job_service", None) is None

    monkeypatch.setenv("AIRUNNER_ADMIN_KEY", "test-admin-key")
    monkeypatch.setenv("AIRUNNER_OFFLINE_MODE", "0")
    monkeypatch.setattr(setup_routes, "is_offline_mode", lambda: False)
    monkeypatch.setattr(setup_routes, "AIRUNNER_BASE_PATH", str(tmp_path))

    async def fake_nltk(_base: str) -> bool:
        return True

    async def fake_start_hf(self, **kwargs) -> str:
        return "dl-job-1"

    monkeypatch.setattr(setup_routes, "_install_nltk_data", fake_nltk)
    monkeypatch.setattr(
        DownloadJobService, "start_huggingface_download", fake_start_hf
    )

    resp = client.post(
        "/api/v1/install",
        headers={"x-admin-key": "test-admin-key"},
        json={
            "enabled_models": {"llm": True},
            "base_path": str(tmp_path),
        },
    )
    assert resp.status_code == 200, resp.text
    assert getattr(app.state, "download_job_service", None) is not None
    assert "dl-job-1" in resp.text


# ---------------------------------------------------------------------------
# T1-07: _mux_mp4 temp cleanup and VideoService queue/history bounds
# ---------------------------------------------------------------------------


def test_mux_mp4_cleans_up_temp_artifacts_on_success_and_failure(
    tmp_path, monkeypatch
):
    """_mux_mp4 leaves no orphaned frames or WAV files on success or failure."""
    from airunner_services.video import pipeline

    frames = [np.zeros((8, 8, 3), dtype=np.uint8)]
    audio = np.zeros(240, dtype=np.float32)

    class FakeSoundFile:
        @staticmethod
        def write(path, data, samplerate=24000):
            Path(path).write_bytes(b"RIFF")

    monkeypatch.setitem(sys.modules, "soundfile", FakeSoundFile)

    def ok_run(cmd, **kwargs):
        Path(cmd[-1]).write_bytes(b"mp4")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", ok_run)
    out_ok = tmp_path / "ok.mp4"
    pipeline._mux_mp4(frames, audio, 24, out_ok)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["ok.mp4"]

    def fail_run(cmd, **kwargs):
        raise subprocess.CalledProcessError(1, cmd)

    monkeypatch.setattr(subprocess, "run", fail_run)
    out_fail = tmp_path / "fail.mp4"
    with pytest.raises(subprocess.CalledProcessError):
        pipeline._mux_mp4(frames, audio, 24, out_fail)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["ok.mp4"]


def test_video_service_enforces_exact_max_queue_and_evicts_terminal_jobs(
    tmp_path,
):
    """VideoService rejects at >= max_queue and evicts old terminal jobs."""
    from airunner_services.video.config import VideoConfig
    from airunner_services.video.contracts import VideoGenerationRequest
    from airunner_services.video.pipeline import VideoResult
    from airunner_services.video.service import QueueFullError, VideoService

    started = threading.Event()
    release = threading.Event()

    class BlockingBackend:
        def run(self, request, out, on_progress):
            started.set()
            release.wait(timeout=5.0)
            out.write_bytes(b"mp4")
            return VideoResult(out, 0.01, 0.0, 0.0)

    cfg = VideoConfig(
        models_dir=str(tmp_path / "models"),
        output_dir=str(tmp_path / "out"),
        input_dir=str(tmp_path / "in"),
        max_queue=2,
        max_history=2,
    )
    service = VideoService(config=cfg, backend=BlockingBackend())
    req = VideoGenerationRequest(prompt="test clip")

    j1 = service.submit(req)
    assert started.wait(timeout=2.0)
    j2 = service.submit(req)
    with pytest.raises(QueueFullError):
        service.submit(req)

    release.set()
    for jid in (j1, j2):
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if service.status(jid).status == "completed":
                break
            time.sleep(0.01)
        assert service.status(jid).status == "completed"

    # Submit two more jobs sequentially; max_history=2 should evict j1, j2
    j3 = service.submit(req)
    j4 = service.submit(req)
    for jid in (j3, j4):
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if service.status(jid).status == "completed":
                break
            time.sleep(0.01)
        assert service.status(jid).status == "completed"

    assert len(service._jobs) <= 2
    assert len(service._outputs) <= 2
    assert j1 not in service._jobs
    assert j2 not in service._jobs


# ---------------------------------------------------------------------------
# T1-08: Art PNG base64 pre-decode bounds + sanitized HTTP 500 responses
# ---------------------------------------------------------------------------


def test_art_png_validate_caps_max_bytes_and_skips_oversized_b64_decode(
    api_client, monkeypatch
):
    """POST /api/v1/art/png/validate caps max_bytes and checks length pre-decode."""
    from airunner_services.api.routes.art_validation_routes import (
        _MAX_PNG_B64_CHARS,
        _MAX_PNG_BYTES,
    )

    client, _app = api_client

    # max_bytes > _MAX_PNG_BYTES rejected at schema boundary
    resp = client.post(
        "/api/v1/art/png/validate",
        json={"image_b64": "AAAA", "max_bytes": _MAX_PNG_BYTES + 1},
    )
    assert resp.status_code == 422

    # Encoded length check happens before base64.b64decode
    def fail_b64decode(*args, **kwargs):
        raise AssertionError("b64decode should not be called for oversized input")

    monkeypatch.setattr(base64, "b64decode", fail_b64decode)

    resp = client.post(
        "/api/v1/art/png/validate",
        json={"image_b64": "A" * 100, "max_bytes": 10},
    )
    assert resp.status_code == 200
    assert resp.json()["valid"] is False
    assert resp.json()["error"] == "too_large"

    oversized_resp = client.post(
        "/api/v1/art/png/validate",
        json={"image_b64": "A" * (_MAX_PNG_B64_CHARS + 1)},
    )
    assert oversized_resp.status_code == 422


def test_art_generation_routes_sanitize_http_500_details(
    api_client, monkeypatch
):
    """Art start and result routes do not leak raw exception details on 500."""
    from airunner_services.api.routes import art_generation_job_routes
    from airunner_services.api.routes import art_generation_start_routes

    client, _app = api_client
    secret_exc = RuntimeError("INTERNAL_SECRET_STACK_DETAIL")

    async def boom_start(*args, **kwargs):
        raise secret_exc

    monkeypatch.setattr(
        art_generation_start_routes, "create_generation_job", boom_start
    )
    resp = client.post(
        "/api/v1/art/generate",
        json={"prompt": "a mountain"},
    )
    assert resp.status_code == 500
    assert "INTERNAL_SECRET_STACK_DETAIL" not in resp.text

    fake_job = SimpleNamespace(status=SimpleNamespace(value="completed"))

    async def fake_require_job(_job_id: str):
        return fake_job

    def boom_result(_job):
        raise secret_exc

    monkeypatch.setattr(
        art_generation_job_routes, "require_job", fake_require_job
    )
    monkeypatch.setattr(
        art_generation_job_routes, "require_completed_job", lambda _j: None
    )
    monkeypatch.setattr(
        art_generation_job_routes, "require_result_payload", boom_result
    )

    for url in ("/api/v1/art/result/job-1", "/api/v1/art/result/job-1/0"):
        res = client.get(url)
        assert res.status_code == 500
        assert "INTERNAL_SECRET_STACK_DETAIL" not in res.text


# ---------------------------------------------------------------------------
# T1-11: Dead _activate_facehugger_shield shim removed from native launcher
# ---------------------------------------------------------------------------


def test_native_launcher_has_no_dead_facehugger_shim():
    """airunner_native.launcher no longer carries dead api/src/model/src shim."""
    from airunner_native import launcher

    assert not hasattr(launcher, "_activate_facehugger_shield")
    assert not hasattr(launcher, "_facehugger_activate_kwargs")
    source = inspect.getsource(launcher)
    assert "api/src" not in source
    assert "model/src" not in source
