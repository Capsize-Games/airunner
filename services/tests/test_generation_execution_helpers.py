"""Unit tests for the generation execution extraction helpers.

_run_stream_once and _publish_generation_completion were extracted
to keep do_generate within the long-function threshold. These
tests pin the stream wiring and the completion publication.
"""

from unittest.mock import MagicMock

import airunner_services.llm.managers.mixins.generation_execution_support as gen_mod
from airunner_services.llm.managers.mixins.generation_execution_support import (
    _publish_generation_completion,
    _run_stream_once,
)


def _owner():
    owner = MagicMock()
    owner.logger = MagicMock()
    owner._workflow_manager = MagicMock()
    return owner


def test_run_stream_once_initializes_accumulators(monkeypatch):
    owner = _owner()
    monkeypatch.setattr(
        gen_mod, "run_generation_stream", MagicMock(return_value="r")
    )
    result, complete, sequence = _run_stream_once(
        owner, "p", MagicMock(), None
    )
    assert result == "r"
    assert complete == [""]
    assert sequence == [0]
    assert owner._interrupted is False


def test_publish_completion_threads_totals(monkeypatch):
    owner = _owner()
    llm_request = MagicMock()
    llm_request.raw_mode = False
    llm_request.client_tools = None
    next_message = MagicMock()
    monkeypatch.setattr(
        gen_mod, "extract_usage_tokens", lambda result: (1, 2, 3)
    )
    monkeypatch.setattr(
        gen_mod, "executed_tools_from_workflow", lambda wm: ["t"]
    )
    monkeypatch.setattr(gen_mod, "_finalize_visible_response", MagicMock())
    monkeypatch.setattr(
        gen_mod, "_final_visible_message", lambda *a: "vis"
    )
    sent = []
    monkeypatch.setattr(
        gen_mod, "send_end_of_message", lambda *a: sent.append(a)
    )
    tools = _publish_generation_completion(
        owner, "p", llm_request, "result", ["hi"], [0]
    )
    assert tools == ["t"]
    assert len(sent) == 1
    _, _, _, _, _, _, _, final_message, client_tools = sent[0]
    assert final_message == "vis"
    assert client_tools is None
