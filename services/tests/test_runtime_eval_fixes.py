"""Regression tests for GPU offload, long-context budget, and mapper init."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from langchain_core.messages import HumanMessage

from airunner_services.llm.managers.mixins.component_loader_mixin import (
    ComponentLoaderMixin,
)
from airunner_services.llm.managers.mixins.node_prompt_assembly_helper import (
    NodePromptAssemblyHelper,
)
from airunner_services.llm.workflow_manager import _build_token_counter
from airunner_services.runtimes.art_daemon_runtime_settings import (
    resolve_art_daemon_runtime_settings,
)
from airunner_services.runtimes.sidecar_art_launcher import (
    SidecarArtLauncher,
)
from airunner_services.runtimes.sidecar_tts_launcher import (
    SidecarTTSLauncher,
)
from airunner_services.runtimes.tts_daemon_runtime_settings import (
    resolve_tts_daemon_runtime_settings,
)


def test_resolve_max_history_tokens_scales_with_model_context() -> None:
    """History budget scales with the loaded model's n_ctx."""
    loader = ComponentLoaderMixin()
    loader._chat_model = SimpleNamespace(n_ctx=32768)
    assert loader._resolve_max_history_tokens() == 31744

    loader._chat_model = SimpleNamespace(n_ctx=4096)
    assert loader._resolve_max_history_tokens() == 3840

    loader._chat_model = SimpleNamespace()
    assert loader._resolve_max_history_tokens() == 8000


def test_token_counter_uses_model_tokenizer_over_char_heuristic() -> None:
    """Model tokenizer prevents premature truncation of long prompts."""
    long_text = "x" * 160000
    llama = SimpleNamespace(tokenize=lambda raw: [1] * 29998)
    chat_model = SimpleNamespace(_llama=llama)
    counter = _build_token_counter(chat_model)

    owner = SimpleNamespace(
        _max_history_tokens=31744,
        _token_counter=counter,
    )
    helper = NodePromptAssemblyHelper(owner)
    trimmed = helper.trim_messages([HumanMessage(content=long_text)])

    assert len(trimmed) == 1
    assert trimmed[0].content == long_text


def test_token_counter_falls_back_when_tokenizer_unavailable() -> None:
    """Token counter falls back cleanly without a model tokenizer."""
    counter = _build_token_counter(SimpleNamespace())
    assert counter([HumanMessage(content="hello world")]) > 0


def test_database_models_configure_mappers_with_file_logging_enabled() -> None:
    """AIRUNNER_SAVE_LOG_TO_FILE=1 does not break Chatbot mapper init."""
    root = Path(__file__).resolve().parents[2]
    env = os.environ.copy()
    env["AIRUNNER_SAVE_LOG_TO_FILE"] = "1"
    env["PYTHONPATH"] = os.pathsep.join(
        [str(root / "services" / "src"), str(root / "native" / "src")]
    )
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from airunner_services.database import models; "
                "from sqlalchemy.orm import configure_mappers; "
                "configure_mappers()"
            ),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_internal_sidecar_launchers_enforce_loopback_auth(
    monkeypatch, tmp_path
) -> None:
    """Art/TTS sidecars strip parent API keys and enforce loopback auth."""
    monkeypatch.setenv("AIRUNNER_REQUIRE_API_KEY", "1")
    monkeypatch.setenv("AIRUNNER_API_KEY", "parent-secret-token")
    monkeypatch.setenv("AIRUNNER_INSECURE_NO_AUTH", "1")
    monkeypatch.setenv("AIRUNNER_BASE_PATH", str(tmp_path))

    art = SidecarArtLauncher(resolve_art_daemon_runtime_settings())
    tts = SidecarTTSLauncher(resolve_tts_daemon_runtime_settings())
    for env in (art._environment(), tts._environment()):
        assert "AIRUNNER_API_KEY" not in env
        assert env["AIRUNNER_REQUIRE_API_KEY"] == "0"
        assert env["AIRUNNER_INSECURE_NO_AUTH"] == "0"


def test_sd_signal_handler_uses_shared_requested_action_attr() -> None:
    """SDSignalHandlersMixin reads SDWorker _requested_action cleanly."""
    from airunner_common.contract_enums import ModelType
    from airunner_services.workers.sd_worker import (
        ModelAction,
        SDSignalHandlersMixin,
    )

    class DummyWorker(SDSignalHandlersMixin):
        def __init__(self) -> None:
            self._model_manager = object()
            self._requested_action = ModelAction.CLEAR
            self.unloaded = False

        def on_unload_art_signal(self) -> None:
            self.unloaded = True

    worker = DummyWorker()
    worker.on_model_status_changed_signal({"model": ModelType.SD})
    assert worker.unloaded is True
    assert worker._requested_action is ModelAction.NONE


def test_sidecar_art_result_payload_fetches_all_batch_images() -> None:
    """SidecarArtClient fetches indexed /result/{job_id}/{i} for batches."""
    import base64
    from airunner_services.runtimes.sidecar_art_client import SidecarArtClient

    seen_paths: list[str] = []
    client = object.__new__(SidecarArtClient)

    def fake_request(method: str, path: str, expect_json: bool = True):
        assert method == "GET" and expect_json is False
        seen_paths.append(path)
        return f"png:{path}".encode("ascii")

    client._request = fake_request
    payload = client._result_payload("job-9", image_count=2)
    assert seen_paths == ["/result/job-9/0", "/result/job-9/1"]
    assert payload["image_count"] == 2
    assert [base64.b64decode(x) for x in payload["images"]] == [
        b"png:/result/job-9/0",
        b"png:/result/job-9/1",
    ]


def test_local_fallback_art_batch_uses_single_sample_loop() -> None:
    """API num_images=2 uses images_per_batch=2 with n_samples=1."""
    from queue import Queue
    from airunner_services.runtimes.contracts import ArtInvocationRequest
    from airunner_services.runtimes.local_fallback import (
        LocalFallbackArtClient,
    )

    client = object.__new__(LocalFallbackArtClient)
    req = client._construct_image_request(
        ArtInvocationRequest(prompt="test", num_images=2), {}, Queue()
    )
    assert req.n_samples == 1
    assert req.images_per_batch == 2


def test_handle_generation_results_does_not_mutate_pipeline_data() -> None:
    """Export metadata must not leak into pipeline kwargs dict."""
    from airunner_services.art.managers.stablediffusion.mixins import (
        sd_image_generation_mixin as mod,
    )

    class DummyMgr(mod.SDImageGenerationMixin):
        def __init__(self) -> None:
            self.image_request = SimpleNamespace(steps=8, callback=None)
            self.api = SimpleNamespace(
                art=SimpleNamespace(final_progress_update=lambda total: None),
                worker_response=lambda code, message: None,
            )
            self.queued: list[dict] = []
            self.image_export_worker = SimpleNamespace(
                add_to_queue=self.queued.append
            )

        def _apply_mandatory_output_gate(self, images):
            return images

        def _gate_nsfw_images(self, images):
            return images, [False] * len(images)

        def _build_export_data(self, nsfw_flags):
            return {"current_prompt": "hello", "nsfw_detected": nsfw_flags}

        def _build_image_response(self, data, images):
            assert data["current_prompt"] == "hello"
            return object(), None

    data = {"prompt": "hello", "num_images_per_prompt": 2}
    assert DummyMgr()._handle_generation_results(data, {"images": [object()]})
    assert "current_prompt" not in data


def test_local_fallback_tts_loads_espeak_cli_without_worker(
    monkeypatch,
) -> None:
    """Headless eSpeak load/unload succeeds via CLI when worker is absent."""
    from airunner_services.ipc.messages import EnvelopeStatus
    from airunner_services.runtimes.local_fallback import (
        LocalFallbackTTSClient,
    )

    client = LocalFallbackTTSClient(
        signal_source=SimpleNamespace(emit_signal=lambda *a, **k: None)
    )
    monkeypatch.setattr(
        client._espeak_cli_renderer, "catalogue", lambda: ("en",)
    )
    loaded = client._load_model("req-espeak", "Espeak")
    assert loaded.status is EnvelopeStatus.SUCCEEDED
    assert client._espeak_cli_ready is True

    unloaded = client._unload_model("req-espeak-off")
    assert unloaded.status is EnvelopeStatus.SUCCEEDED
    assert client._espeak_cli_ready is False
