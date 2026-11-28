"""Unit tests for the TTS stream-signal extraction helpers.

_skip_stream_response, _buffer_stream_chunk, and
_queue_daemon_final_message were extracted to keep
on_llm_text_streamed_signal within the long-function threshold.
These tests pin the skip gates, the buffering, and the daemon
final-message publication.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

from airunner_services.workers.tts_generator_worker import (
    TTSGeneratorWorker,
)


def _make_worker():
    worker = TTSGeneratorWorker.__new__(TTSGeneratorWorker)
    worker._llm_raw_visible_chunks = []
    worker.logger = MagicMock()
    return worker


def _enable_tts(monkeypatch, enabled=True):
    monkeypatch.setattr(
        TTSGeneratorWorker, "tts_enabled", property(lambda self: enabled)
    )


def _response(**overrides):
    base = {
        "message": "hi",
        "action": "chat",
        "is_system_message": False,
        "skip_tts_stream": False,
        "is_end_of_message": False,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def test_skip_on_worker_flag(monkeypatch):
    _enable_tts(monkeypatch)
    worker = _make_worker()
    assert (
        worker._skip_stream_response(
            {"_skip_worker_manager_tts": True}, _response()
        )
        is True
    )


def test_skip_on_tts_disabled(monkeypatch):
    _enable_tts(monkeypatch, False)
    worker = _make_worker()
    assert worker._skip_stream_response({}, _response()) is True


def test_skip_on_image_action(monkeypatch):
    _enable_tts(monkeypatch)
    worker = _make_worker()
    response = _response()
    response.action = MagicMock()
    from airunner_common.contract_enums import LLMActionType

    response.action = LLMActionType.GENERATE_IMAGE
    assert worker._skip_stream_response({}, response) is True


def test_no_skip_for_normal_response(monkeypatch):
    _enable_tts(monkeypatch)
    worker = _make_worker()
    assert worker._skip_stream_response({}, _response()) is False


def test_buffer_appends_cleaned_chunk():
    worker = _make_worker()
    worker._buffer_stream_chunk(_response(message=" hello </s> "))
    assert worker._llm_raw_visible_chunks == ["hello "]


def test_daemon_final_message_publishes(monkeypatch):
    worker = _make_worker()
    worker.do_interrupt = False
    worker._generate_daemon_visible_reply_async = MagicMock()
    monkeypatch.setattr(
        TTSGeneratorWorker,
        "_current_visible_tts_text",
        staticmethod(lambda self: "hello"),
    )
    reset = MagicMock()
    monkeypatch.setattr(
        TTSGeneratorWorker, "_reset_llm_stream_state", reset
    )
    worker._queue_daemon_final_message(_response(is_end_of_message=True))
    worker._generate_daemon_visible_reply_async.assert_called_once_with(
        "hello."
    )
    reset.assert_called_once()


def test_daemon_final_message_skipped_mid_stream():
    worker = _make_worker()
    worker.do_interrupt = False
    worker._generate_daemon_visible_reply_async = MagicMock()
    worker._queue_daemon_final_message(_response(is_end_of_message=False))
    worker._generate_daemon_visible_reply_async.assert_not_called()
