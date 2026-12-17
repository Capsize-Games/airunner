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
