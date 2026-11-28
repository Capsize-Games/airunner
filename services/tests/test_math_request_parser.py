"""Unit tests for the math worker request parser extraction.

_parse_math_request was extracted to keep worker_main within the
long-function threshold. These tests pin the happy path, the
byte cap, and the validation rejections via fake stdin/stdout.
"""

import io
import json

from airunner_services.llm.core.math_worker import _parse_math_request


class _FakeStdin:
    def __init__(self, raw):
        self.buffer = io.BytesIO(raw)


class _FakeStdout(io.StringIO):
    pass


def _patched(monkeypatch, raw):
    fake_in = _FakeStdin(raw)
    fake_out = _FakeStdout()
    monkeypatch.setattr("sys.stdin", fake_in)
    monkeypatch.setattr("sys.stdout", fake_out)
    return fake_out


def test_happy_path_returns_tuple(monkeypatch):
    _patched(
        monkeypatch,
        json.dumps({"history": ["a"], "code": "1+1", "timeout_ms": 5}).encode(),
    )
    assert _parse_math_request() == (["a"], "1+1", 5)


def test_byte_cap_rejected(monkeypatch):
    from airunner_services.llm.core.math_worker import MAX_REQUEST_BYTES

    _patched(monkeypatch, b"x" * (MAX_REQUEST_BYTES + 1))
    assert _parse_math_request() is None


def test_bad_history_rejected(monkeypatch):
    _patched(monkeypatch, json.dumps({"history": "no", "code": "x"}).encode())
    assert _parse_math_request() is None


def test_missing_code_rejected(monkeypatch):
    _patched(monkeypatch, json.dumps({"history": [], "code": "  "}).encode())
    assert _parse_math_request() is None


def test_invalid_json_rejected(monkeypatch):
    _patched(monkeypatch, b"not json{")
    assert _parse_math_request() is None
