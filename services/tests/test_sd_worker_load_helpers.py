"""Unit tests for the SD worker model-load extraction helpers.

_run_model_load and _report_model_load_outcome were extracted to
keep load_model_manager within the long-function threshold. These
tests pin the reload/load branching, the signature recording, and
the callback outcomes.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

from airunner_services.workers.sd_worker import SDWorker


def _make_worker():
    worker = SDWorker.__new__(SDWorker)
    worker.logger = MagicMock()
    worker._record_loaded_model_signature = MagicMock()
    worker._update_art_activity_timestamp = MagicMock()
    worker._has_terminal_model_load_failure = MagicMock(return_value=False)
    return worker


def _manager(loaded=True):
    manager = MagicMock()
    manager.model_is_loaded = loaded
    manager._pipe = object()
    return manager


def test_reload_path_records_signature():
    worker = _make_worker()
    mm = _manager(loaded=True)
    worker._run_model_load(mm, True, SimpleNamespace())
    mm.reload.assert_called_once()
    mm.load.assert_not_called()
    worker._record_loaded_model_signature.assert_called_once()


def test_load_path_when_not_loaded():
    worker = _make_worker()
    mm = _manager(loaded=False)
    mm.model_is_loaded = False
    worker._run_model_load(mm, False, SimpleNamespace(model_path="/m", version="v"))
    mm.load.assert_called_once()
    mm.reload.assert_not_called()


def test_no_reload_no_load_when_loaded():
    worker = _make_worker()
    mm = _manager(loaded=True)
    worker._run_model_load(mm, False, SimpleNamespace())
    mm.load.assert_not_called()
    mm.reload.assert_not_called()


def test_outcome_loaded_invokes_callback():
    worker = _make_worker()
    mm = _manager(loaded=True)
    callback = MagicMock()
    data = {"callback": callback}
    worker._report_model_load_outcome(data, mm)
    callback.assert_called_once_with(data)


def test_outcome_failed_invokes_callback():
    worker = _make_worker()
    worker._has_terminal_model_load_failure.return_value = True
    mm = _manager(loaded=False)
    callback = MagicMock()
    worker._report_model_load_outcome({"callback": callback}, mm)
    callback.assert_called_once()


def test_outcome_pending_without_callback_logs():
    worker = _make_worker()
    mm = _manager(loaded=False)
    worker._report_model_load_outcome({"callback": None}, mm)
    worker._has_terminal_model_load_failure.assert_called_once()
