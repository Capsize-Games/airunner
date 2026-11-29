"""Unit tests for the streaming-response extraction helpers.

_apply_requested_max_tokens and _build_final_message were
extracted to keep generate_streaming_response under the
long-function threshold. These tests pin the max-token swap and
the final message assembly rules.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

from airunner_services.llm.managers.mixins.node_streaming_response_helper import (
    NodeStreamingResponseHelper,
)
from airunner_services.llm.managers.mixins.node_streaming_state import (
    StreamingState,
)


def _make_helper(owner=None):
    helper = NodeStreamingResponseHelper.__new__(
        NodeStreamingResponseHelper
    )
    helper._owner = owner or MagicMock()
    return helper


def _chat_model(max_tokens=100):
    model = MagicMock()
    type(model).max_tokens = max_tokens
    return model


def test_apply_requested_sets_and_returns_original():
    owner = MagicMock()
    owner._chat_model = _chat_model(100)
    helper = _make_helper(owner)
    original = helper._apply_requested_max_tokens({"max_tokens": 50})
    assert original == 100
    assert owner._chat_model.max_tokens == 50


def test_apply_requested_prefers_max_new_tokens():
    owner = MagicMock()
    owner._chat_model = _chat_model(100)
    helper = _make_helper(owner)
    helper._apply_requested_max_tokens(
        {"max_new_tokens": 7, "max_tokens": 50}
    )
    assert owner._chat_model.max_tokens == 7


def test_apply_requested_noop_without_request():
    owner = MagicMock()
    owner._chat_model = _chat_model(100)
    helper = _make_helper(owner)
    assert helper._apply_requested_max_tokens({}) is None
    assert owner._chat_model.max_tokens == 100


def test_build_final_message_tool_call_fallback():
    owner = MagicMock()
    owner._token_callback = None
    helper = _make_helper(owner)
    helper._thinking_helper = MagicMock()
    helper._thinking_helper.thinking_to_save.return_value = "think"
    owner._get_response_generation_helper.return_value.create_streamed_message.return_value = "msg"
    state = StreamingState()
    state.last_tool_call_raw_text = "<tool_call>raw</tool_call>"
    out = helper._build_final_message(state)
    assert state.streamed_content == ["<tool_call>raw</tool_call>"]
    assert out == "msg"


def test_build_final_message_stalled_empty():
    owner = MagicMock()
    owner._token_callback = MagicMock()
    helper = _make_helper(owner)
    state = StreamingState()
    out = helper._build_final_message(state)
    assert out.content == ""
    assert out.additional_kwargs == {"error": "no_generation_chunks"}
    owner._token_callback.assert_called_once_with("[generation stalled]")


def test_build_final_message_streamed_content_wins():
    owner = MagicMock()
    owner._token_callback = None
    helper = _make_helper(owner)
    helper._thinking_helper = MagicMock()
    helper._thinking_helper.thinking_to_save.return_value = None
    created = MagicMock(return_value="built")
    owner._get_response_generation_helper.return_value.create_streamed_message = created
    state = StreamingState()
    state.streamed_content = ["hi"]
    state.last_chunk_message = MagicMock()
    out = helper._build_final_message(state)
    assert out == "built"
