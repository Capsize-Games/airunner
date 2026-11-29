"""Unit tests for the math worker subprocess extraction helpers.

_spawn_math_worker, _collect_worker_output, _check_worker_exit,
and _parse_worker_response were extracted to keep _run_in_worker
within the long-function threshold. These tests pin the spawn
failure mapping, the timeout kill, and the exit/parse checks.
"""

import subprocess
from unittest.mock import MagicMock

import pytest

from airunner_services.llm.core.math_executor import (
    SafePythonExecutor,
    _MathWorkerFailure,
)


def _make_executor():
    executor = SafePythonExecutor.__new__(SafePythonExecutor)
    executor.timeout = 5
    executor.last_worker_pid = None
    return executor


def test_spawn_oserror_maps_to_none(monkeypatch):
    import airunner_services.llm.core.math_executor as math_mod

    monkeypatch.setattr(
        math_mod.subprocess, "Popen", MagicMock(side_effect=OSError("x"))
    )
    executor = _make_executor()
    assert executor._spawn_math_worker() is None


def test_spawn_records_pid(monkeypatch):
    import airunner_services.llm.core.math_executor as math_mod

    proc = MagicMock()
    proc.pid = 123
    monkeypatch.setattr(
        math_mod.subprocess, "Popen", MagicMock(return_value=proc)
    )
    executor = _make_executor()
    assert executor._spawn_math_worker() is proc
    assert executor.last_worker_pid == 123


def test_collect_timeout_kills_and_raises():
    executor = _make_executor()
    proc = MagicMock()
    proc.communicate.side_effect = subprocess.TimeoutExpired("x", 1)
    with pytest.raises(_MathWorkerFailure) as excinfo:
        executor._collect_worker_output(proc, b"payload")
    assert "timed out" in excinfo.value.args[0]
    proc.kill.assert_called_once()


def test_collect_success_returns_output():
    executor = _make_executor()
    proc = MagicMock()
    proc.communicate.return_value = (b"out", b"")
    assert executor._collect_worker_output(proc, b"p") == (b"out", b"")


def test_check_worker_exit_none_on_clean():
    proc = MagicMock()
    proc.returncode = 0
    assert SafePythonExecutor._check_worker_exit(proc, b"") is None


def test_check_worker_exit_reports_status():
    proc = MagicMock()
    proc.returncode = 2
    error = SafePythonExecutor._check_worker_exit(proc, b"trace tail")
    assert "exited with status 2" in error
    assert "trace tail" in error


def test_parse_worker_response_invalid_raises():
    with pytest.raises(_MathWorkerFailure) as excinfo:
        SafePythonExecutor._parse_worker_response(b"not json{")
    assert "invalid response" in excinfo.value.args[0]
