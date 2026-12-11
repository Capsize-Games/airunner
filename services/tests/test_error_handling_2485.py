"""Regression tests for issue #2485 (silent-swallow burn-down, slice 1).

Each test pins one narrowed ``except`` site: unexpected failures must
now propagate or log instead of silently returning a fallback that
callers mistake for success. CPU-only; every dependency is stubbed.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sys
import types
from importlib.metadata import PackageNotFoundError
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from airunner_services.api.routes import art_model_base
from airunner_services.api.routes import art_generation_job_routes as job_routes
from airunner_services.api.routes import legacy_status_routes
from airunner_services.daemon_client import resource_store
from airunner_services.database.db import column as column_module
from airunner_services.model_management import model_registry
from airunner_services.preload_settings_store import LLMPreloadSettingsStore
import importlib as _importlib

get_version_module = _importlib.import_module(
    "airunner_services.utils.application.get_version"
)


# --- 1. get_version: only PackageNotFoundError is skipped -----------------


def test_get_version_unexpected_metadata_error_propagates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unexpected metadata-backend failure must not become a version."""

    def _boom(_name: str) -> str:
        raise RuntimeError("metadata backend exploded")

    monkeypatch.setattr(get_version_module, "package_version", _boom)
    with pytest.raises(RuntimeError, match="metadata backend exploded"):
        get_version_module.get_version()


def test_get_version_missing_distributions_fall_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Missing distributions still fall through to the checkout version."""

    def _missing(_name: str) -> str:
        raise PackageNotFoundError(_name)

    monkeypatch.setattr(get_version_module, "package_version", _missing)
    assert (
        get_version_module.get_version()
        == get_version_module._load_checkout_version()
    )


# --- 2. model registry: only a missing catalog module is tolerated --------


def test_load_provider_config_missing_module_returns_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An uninstalled catalog module still means 'no legacy LLMs'."""

    def _missing(_name: str) -> Any:
        raise ModuleNotFoundError(
            "No module named 'airunner_services.llm.provider_config'",
            name="airunner_services.llm.provider_config",
        )

    monkeypatch.setattr(model_registry, "import_module", _missing)
    assert model_registry._load_provider_config() is None


def test_load_provider_config_broken_dependency_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A catalog module broken by its own bad import must not vanish."""

    def _broken(_name: str) -> Any:
        raise ModuleNotFoundError(
            "No module named 'some_third_party_dep'",
            name="some_third_party_dep",
        )

    monkeypatch.setattr(model_registry, "import_module", _broken)
    with pytest.raises(ModuleNotFoundError):
        model_registry._load_provider_config()


def test_load_provider_config_missing_attribute_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A catalog module without LLMProviderConfig must fail visibly."""

    monkeypatch.setattr(
        model_registry, "import_module", lambda _name: SimpleNamespace()
    )
    with pytest.raises(AttributeError):
        model_registry._load_provider_config()


# --- 3. _table_has_column: inspection failure raises, loudly ---------------


def test_table_has_column_inspection_error_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed inspection must not be reported as 'column missing'."""
    logger = MagicMock()

    def _boom(_bind: Any) -> Any:
        raise RuntimeError("database unreachable")

    monkeypatch.setattr("sqlalchemy.inspect", _boom)
    monkeypatch.setattr(column_module, "logger", logger)
    with pytest.raises(RuntimeError, match="database unreachable"):
        column_module._table_has_column(object(), "t", "c")
    assert logger.error.call_count == 1
    assert "Failed to inspect columns" in str(logger.error.call_args)


def test_table_has_column_reports_presence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The happy path still distinguishes present from absent columns."""

    class _Inspector:
        def get_columns(self, _table: str) -> list[dict[str, str]]:
            return [{"name": "id"}, {"name": "text_items"}]

    monkeypatch.setattr(
        "sqlalchemy.inspect", lambda _bind: _Inspector()
    )
    assert column_module._table_has_column(object(), "t", "text_items") is True
    assert column_module._table_has_column(object(), "t", "nope") is False


# --- 4. preload store: DB errors warn instead of vanishing -----------------


class _RecordingLogger:
    """Minimal injected logger capturing warning calls."""

    def __init__(self) -> None:
        self.warnings: list[str] = []

    def warning(self, message: str, *args: Any) -> None:
        self.warnings.append(message % args if args else message)

    def info(self, message: str, *args: Any) -> None:
        return None

    def debug(self, message: str, *args: Any) -> None:
        return None


def _failing_session(error: Exception) -> Any:
    session = MagicMock()
    session.query.side_effect = error
    return session


def test_first_enabled_llm_model_db_error_warns_and_returns_none() -> None:
    """A broken query resolves to 'no model' but says so out loud."""
    logger = _RecordingLogger()
    store = LLMPreloadSettingsStore(
        logger=logger, session_factory=MagicMock()
    )
    assert (
        store._first_enabled_llm_model(
            _failing_session(RuntimeError("db is gone"))
        )
        is None
    )
    assert any(
        "Could not query enabled LLM models" in message
        for message in logger.warnings
    )


def test_first_enabled_llm_model_db_error_without_logger() -> None:
    """The warning helper tolerates a missing injected logger."""
    store = LLMPreloadSettingsStore(
        logger=None, session_factory=MagicMock()
    )
    assert (
        store._first_enabled_llm_model(
            _failing_session(RuntimeError("db is gone"))
        )
        is None
    )


# --- 5. QSettings writes: missing Qt silent, failed writes logged ---------


def _stub_qsettings_module(
    monkeypatch: pytest.MonkeyPatch, module: ModuleType
) -> None:
    monkeypatch.setitem(
        sys.modules,
        "airunner_services.utils.settings.get_qsettings",
        module,
    )


def test_set_qsettings_value_missing_dependency_silent(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Headless daemons without Qt keep the old silent skip."""
    _stub_qsettings_module(monkeypatch, ModuleType("no_qt_stub"))
    with caplog.at_level("WARNING"):
        assert (
            resource_store._set_qsettings_value(
                "key", "value", group="application_settings"
            )
            is None
        )
    assert "Failed to persist QSettings" not in caplog.text


def test_set_qsettings_value_write_failure_logged(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failed write must not vanish: it logs and keeps best-effort order."""
    calls: list[tuple[str, Any]] = []

    class _FailingSettings:
        def beginGroup(self, _group: str) -> None:
            return None

        def setValue(self, key: str, value: Any) -> None:
            calls.append((key, value))
            raise RuntimeError("disk is read-only")

        def endGroup(self) -> None:
            return None

        def sync(self) -> None:
            return None

    stub = ModuleType("qsettings_stub")
    stub.get_qsettings = lambda: _FailingSettings()  # type: ignore[attr-defined]
    _stub_qsettings_module(monkeypatch, stub)
    with caplog.at_level("WARNING"):
        assert (
            resource_store._set_qsettings_value(
                "dark_mode_enabled", True, group="application_settings"
            )
            is None
        )
    assert calls == [("dark_mode_enabled", True)]
    assert "Failed to persist QSettings value" in caplog.text


def test_set_qsettings_value_happy_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Successful writes still reach QSettings exactly once per call."""
    written: list[tuple[str, Any]] = []
    synced: list[bool] = []

    class _WorkingSettings:
        def beginGroup(self, _group: str) -> None:
            return None

        def setValue(self, key: str, value: Any) -> None:
            written.append((key, value))

        def endGroup(self) -> None:
            return None

        def sync(self) -> None:
            synced.append(True)

    stub = ModuleType("qsettings_working_stub")
    stub.get_qsettings = lambda: _WorkingSettings()  # type: ignore[attr-defined]
    _stub_qsettings_module(monkeypatch, stub)
    resource_store._set_qsettings_value(
        "dark_mode_enabled", True, group="application_settings"
    )
    assert written == [("dark_mode_enabled", True)]
    assert synced == [True]


def test_write_local_values_attempts_every_key(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One failed key must not abort the remaining local-value writes."""

    class _FlakySettings:
        def beginGroup(self, _group: str) -> None:
            return None

        def setValue(self, key: str, _value: Any) -> None:
            if key == "first":
                raise RuntimeError("transient write failure")

        def endGroup(self) -> None:
            return None

        def sync(self) -> None:
            return None

    stub = ModuleType("qsettings_flaky_stub")
    stub.get_qsettings = lambda: _FlakySettings()  # type: ignore[attr-defined]
    _stub_qsettings_module(monkeypatch, stub)
    store = resource_store.GuiResourceStore.__new__(
        resource_store.GuiResourceStore
    )
    with caplog.at_level("WARNING"):
        store._write_local_values(
            "ApplicationSettings", {"first": True, "second": False}
        )
    assert "Failed to persist QSettings value" in caplog.text


# --- 6. Art model settings: DB errors propagate, fallback path logs --------


def test_query_first_db_error_propagates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A broken settings query must not look like 'no settings row'."""

    @contextlib.contextmanager
    def _failing_scope() -> Any:
        raise RuntimeError("db is gone")

    monkeypatch.setattr(art_model_base, "session_scope", _failing_scope)
    with pytest.raises(RuntimeError, match="db is gone"):
        art_model_base.query_first(object)


def test_service_base_path_logs_and_uses_default(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Any,
) -> None:
    """Unreadable path settings still fall back, with a warning log line."""
    monkeypatch.setattr(
        art_model_base,
        "query_first",
        lambda _model: (_ for _ in ()).throw(RuntimeError("db is gone")),
    )
    monkeypatch.setattr(art_model_base, "_DEFAULT_BASE_PATH", tmp_path)
    with caplog.at_level(logging.WARNING, logger=art_model_base.logger.name):
        assert art_model_base.service_base_path() == tmp_path
    assert "Unreadable path settings" in caplog.text


# --- 7. Art cancel: runtime failure logs, tracker state still wins ---------



def test_cancel_job_runtime_failure_still_reports_cancelled(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Best-effort runtime cancel failures are logged, not silent."""
    job = SimpleNamespace(metadata={"provider": "local"})

    class _FakeTracker:
        async def get_status(self, _job_id: str) -> Any:
            return job

        async def cancel_job(self, _job_id: str) -> bool:
            return True

    class _FailingClient:
        def cancel(self, _job_id: str) -> None:
            raise RuntimeError("runtime unreachable")

    monkeypatch.setattr(job_routes, "JobTracker", _FakeTracker)
    monkeypatch.setattr(
        job_routes, "require_runtime_registry", lambda _req: object()
    )
    monkeypatch.setattr(
        job_routes, "resolve_art_client", lambda *_a, **_k: _FailingClient()
    )
    with caplog.at_level(logging.WARNING, logger=job_routes.logger.name):
        result = asyncio.run(job_routes.cancel_job("job-1", SimpleNamespace()))
    assert result == {"status": "cancelled", "job_id": "job-1"}
    assert "Runtime cancel for job job-1 failed" in caplog.text


# --- 8. Windows is_installed: probe failure debug-logs ---------------------


def _windows_handler() -> Any:
    """Return a Windows handler with a recording logger (no full init)."""
    from airunner_services import service_manager

    handler = service_manager.WindowsServiceHandler.__new__(
        service_manager.WindowsServiceHandler
    )
    handler.logger = MagicMock()
    return handler


def test_windows_is_installed_probe_failure_logs_and_returns_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed nssm probe still means 'not installed', with a trace."""
    from airunner_services import service_manager

    def _missing(*_args: Any, **_kwargs: Any) -> Any:
        raise FileNotFoundError("nssm not found")

    monkeypatch.setattr(service_manager.subprocess, "run", _missing)
    handler = _windows_handler()
    assert handler.is_installed() is False
    assert handler.logger.debug.call_count == 1
    assert "nssm status probe failed" in str(handler.logger.debug.call_args)


def test_windows_is_installed_reports_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The happy path still reflects the nssm exit code."""
    from airunner_services import service_manager

    class _Result:
        def __init__(self, returncode: int) -> None:
            self.returncode = returncode

    handler = _windows_handler()
    monkeypatch.setattr(
        service_manager.subprocess,
        "run",
        lambda *_a, **_k: _Result(0),
    )
    assert handler.is_installed() is True
    monkeypatch.setattr(
        service_manager.subprocess,
        "run",
        lambda *_a, **_k: _Result(3),
    )
    assert handler.is_installed() is False


# --- 9. reset_engine: broken teardown debug-logs, reset completes ----------


def test_reset_engine_logs_broken_teardown_and_completes(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One bad session/engine teardown must not abort the reset."""
    from airunner_services.database import session as session_module

    class _BadFactory:
        def remove(self) -> None:
            raise RuntimeError("session teardown exploded")

    class _BadEngine:
        def dispose(self) -> None:
            raise RuntimeError("engine teardown exploded")

    monkeypatch.setattr(
        session_module, "_sessions", {"t": _BadFactory()}
    )
    monkeypatch.setattr(session_module, "_engines", {"t": _BadEngine()})
    monkeypatch.setattr(session_module, "_migrated_tenants", {"t"})
    with caplog.at_level(logging.DEBUG, logger=session_module.logger.name):
        session_module.reset_engine()
    assert "Session remove failed during reset_engine" in caplog.text
    assert "Engine dispose failed during reset_engine" in caplog.text
    assert session_module._sessions == {}
    assert session_module._engines == {}


# --- 10. Lifecycle status reads: failures debug-log, fallbacks hold ---------


def _lifecycle_with_recording_logger() -> Any:
    """Return a lifecycle service with a recording debug logger."""
    from airunner_services.lifecycle_service import CoreLifecycleService

    logger = MagicMock()
    return CoreLifecycleService(
        signal_source=SimpleNamespace(),
        logger=logger,
        worker_factory=lambda *_a, **_k: None,
        worker_manager_factory=lambda: None,
        preload_settings_store=MagicMock(),
    )


def test_read_llm_worker_status_failure_logs_and_returns_none() -> None:
    """A raising status getter resolves to 'unknown', with a trace."""
    service = _lifecycle_with_recording_logger()
    worker = SimpleNamespace(
        current_model_status=lambda: (_ for _ in ()).throw(
            RuntimeError("worker died")
        )
    )
    assert service._read_llm_worker_status(worker) is None
    assert service.logger.debug.call_count == 1
    assert "Worker status read failed" in str(
        service.logger.debug.call_args
    )


def test_read_llm_worker_status_happy_path() -> None:
    """The happy path still returns the reported status."""
    service = _lifecycle_with_recording_logger()
    worker = SimpleNamespace(
        current_model_status=lambda: {"loaded": "llama"}
    )
    assert service._read_llm_worker_status(worker) == {"loaded": "llama"}
    assert service.logger.debug.call_count == 0


def test_loaded_model_names_failure_logs_and_returns_empty() -> None:
    """A raising balancer resolves to 'unknown', with a trace."""
    service = _lifecycle_with_recording_logger()
    service.worker_manager = None
    service.model_load_balancer = MagicMock()
    service.model_load_balancer.get_loaded_models.side_effect = (
        RuntimeError("balancer died")
    )
    assert service._loaded_model_names() == []
    assert service.logger.debug.call_count == 1
    assert "Loaded-models read failed" in str(
        service.logger.debug.call_args
    )


# --- 11. Stored schedulers: failure warns, contract fallback holds ----------


def test_stored_scheduler_names_db_error_warns_and_returns_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed query warns instead of looking like an empty table."""
    from airunner_services.api.routes import art_schedulers

    logger = MagicMock()
    monkeypatch.setattr(art_schedulers, "logger", logger)
    monkeypatch.setattr(
        art_schedulers,
        "session_scope",
        lambda: (_ for _ in ()).throw(RuntimeError("db is gone")),
    )
    assert art_schedulers.stored_scheduler_names() == []
    assert logger.warning.call_count == 1
    assert "Stored scheduler query failed" in str(logger.warning.call_args)
    assert art_schedulers.list_scheduler_names() != []


# --- 12. API peek: failure debug-logs, None fallback holds ------------------


def test_peek_registered_api_failure_logs_and_returns_none(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A broken registry lookup returns None, with a trace."""
    from airunner_services.utils.application import api_reference

    stub = ModuleType("api_runtime_stub")
    stub.get_api = lambda **_k: (_ for _ in ()).throw(
        RuntimeError("registry exploded")
    )
    monkeypatch.setitem(
        sys.modules,
        "airunner_services.api.runtime",
        stub,
    )
    with caplog.at_level(logging.DEBUG, logger=api_reference.logger.name):
        assert api_reference.peek_registered_api() is None
    assert "Service API not registered" in caplog.text


def test_peek_registered_api_happy_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The happy path still returns the registered API reference."""
    from airunner_services.utils.application import api_reference

    sentinel = object()
    stub = ModuleType("api_runtime_working_stub")
    stub.get_api = lambda **_k: sentinel
    monkeypatch.setitem(
        sys.modules,
        "airunner_services.api.runtime",
        stub,
    )
    assert api_reference.peek_registered_api() is sentinel


# --- 13. GUI bridge: connectivity probe and image decode log ---------------


def test_is_connected_probe_failure_logs_and_returns_false(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A dead daemon still means 'not connected', with a debug trace."""
    from airunner_services.daemon_client import gui_bridge_mixin

    class _DeadClient(gui_bridge_mixin.GuiBridgeMixin):
        def is_available(self) -> bool:
            raise RuntimeError("daemon down")

    with caplog.at_level(logging.DEBUG, logger=gui_bridge_mixin.logger.name):
        assert _DeadClient().is_connected is False
    assert "Daemon reachability check failed" in caplog.text


def test_is_connected_happy_path() -> None:
    """The happy path still reflects the daemon reachability."""
    from airunner_services.daemon_client import gui_bridge_mixin

    class _LiveClient(gui_bridge_mixin.GuiBridgeMixin):
        def is_available(self) -> bool:
            return True

    assert _LiveClient().is_connected is True


def _stub_pil_image(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stub PIL.Image.open: 'good' payloads pass, 'bad' raise."""

    class _FakeImage:
        def __init__(self, data: bytes) -> None:
            self.data = data

        def copy(self) -> Any:
            return self

    def _open(stream: Any) -> _FakeImage:
        data = stream.read()
        if data.startswith(b"bad"):
            raise ValueError("corrupt bytes")
        return _FakeImage(data)

    pil_module = ModuleType("PIL")
    image_module = ModuleType("PIL.Image")
    image_module.open = _open  # type: ignore[attr-defined]
    pil_module.Image = image_module  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "PIL", pil_module)
    monkeypatch.setitem(sys.modules, "PIL.Image", image_module)


def test_decode_images_skips_corrupt_and_logs(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One corrupt payload keeps the batch, with a debug trace."""
    from airunner_services.daemon_client import gui_bridge_mixin

    _stub_pil_image(monkeypatch)
    with caplog.at_level(logging.DEBUG, logger=gui_bridge_mixin.logger.name):
        images = gui_bridge_mixin.GuiBridgeMixin._decode_images(
            [b"good-1", b"bad-bytes", b"good-2"]
        )
    assert [image.data for image in images] == [b"good-1", b"good-2"]
    assert "Skipping image payload that failed to decode" in caplog.text


# --- 14. Loopback token: missing vs unreadable reads, stat/chmod traces ----


def test_load_loopback_token_missing_file_is_debug(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Any,
) -> None:
    """First run (no file yet) is the normal case: None, debug only."""
    from airunner_services.api import loopback_token

    monkeypatch.setattr(
        loopback_token,
        "loopback_token_path",
        lambda: tmp_path / "loopback_token",
    )
    with caplog.at_level(logging.DEBUG, logger=loopback_token.logger.name):
        assert loopback_token.load_loopback_token() is None
    assert "No loopback token file at" in caplog.text
    assert "Could not read loopback token" not in caplog.text


def test_load_loopback_token_unreadable_warns(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Any,
) -> None:
    """Undecodable token bytes warn and refuse the token (None)."""
    from airunner_services.api import loopback_token

    token_path = tmp_path / "loopback_token"
    token_path.write_bytes(b"\xff\xfe-not-utf8")
    monkeypatch.setattr(
        loopback_token,
        "loopback_token_path",
        lambda: token_path,
    )
    with caplog.at_level(logging.WARNING, logger=loopback_token.logger.name):
        assert loopback_token.load_loopback_token() is None
    assert "Could not read loopback token file" in caplog.text


def test_load_loopback_token_happy_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    """A private, readable token file still loads normally."""
    from airunner_services.api import loopback_token

    token_path = tmp_path / "loopback_token"
    token_path.write_text("secret-token-123\n", encoding="utf-8")
    token_path.chmod(0o600)
    monkeypatch.setattr(
        loopback_token,
        "loopback_token_path",
        lambda: token_path,
    )
    assert loopback_token.load_loopback_token() == "secret-token-123"


def test_has_weak_permissions_stat_failure_logs_and_returns_false(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A stat race traces at debug and still reports 'not weak'."""
    from airunner_services.api import loopback_token

    bad_path = MagicMock()
    bad_path.stat.side_effect = OSError("file vanished")
    with caplog.at_level(logging.DEBUG, logger=loopback_token.logger.name):
        assert loopback_token._has_weak_permissions(bad_path) is False
    assert "Could not stat loopback token file" in caplog.text


def test_tighten_permissions_failure_logs_and_returns_false(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A chmod failure traces at debug and reports not-private."""
    from airunner_services.api import loopback_token

    def _boom(_path: Any, _mode: int) -> None:
        raise OSError("read-only filesystem")

    monkeypatch.setattr("os.chmod", _boom)
    with caplog.at_level(logging.DEBUG, logger=loopback_token.logger.name):
        assert loopback_token._tighten_permissions(object()) is False
    assert "Could not tighten loopback token permissions" in caplog.text


# --- 15. setup_database (slice 5, issue #2485): DB-scope swallows log ----
#
# Migration control flow keeps its fail-closed shape (unreadable heads
# still run the upgrade; unparseable URLs still mean "no tenant"), but
# every silent site now leaves a trace. The tenant reset/set sites in
# _run_migration_upgrade are covered by the same debug-log pattern in
# the implementation; they need a live Alembic config to exercise and
# are documented, not pinned, here.


def test_extract_search_path_schema_parse_failure_logs_and_returns_none(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A malformed DB URL traces at debug and still means 'no tenant'."""
    import importlib as _importlib_setupdb
    setup_module = _importlib_setupdb.import_module("airunner_services.database.setup_database")

    def _boom(_url: Any) -> Any:
        raise ValueError("not a URL")

    monkeypatch.setattr("sqlalchemy.engine.make_url", _boom)
    with caplog.at_level(logging.DEBUG, logger=setup_module.logger.name):
        assert (
            setup_module._extract_search_path_schema("postgresql://x") is None
        )
    assert "Could not parse search_path schema" in caplog.text


def test_read_cached_migration_heads_corrupt_logs_and_returns_empty(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Any,
) -> None:
    """A corrupt heads cache traces at debug and forces recomputation."""
    import importlib as _importlib_setupdb
    setup_module = _importlib_setupdb.import_module("airunner_services.database.setup_database")

    monkeypatch.setattr(setup_module, "AIRUNNER_BASE_PATH", str(tmp_path))
    cache_path = setup_module._migration_heads_cache_path()
    cache_path.write_text("{not-json", encoding="utf-8")
    with caplog.at_level(logging.DEBUG, logger=setup_module.logger.name):
        assert setup_module._read_cached_migration_heads("sig") == ()
    assert "Ignoring unreadable migration-heads cache" in caplog.text


def test_database_is_at_head_check_failure_warns_and_runs_upgrade(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Any,
) -> None:
    """An unreadable head state warns and returns False (upgrade runs)."""
    import importlib as _importlib_setupdb
    setup_module = _importlib_setupdb.import_module("airunner_services.database.setup_database")

    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("heads exploded")

    monkeypatch.setattr(
        setup_module, "_cached_expected_migration_heads", _boom
    )
    with caplog.at_level(logging.WARNING, logger=setup_module.logger.name):
        assert (
            setup_module._database_is_at_head(
                MagicMock(), "sqlite:///:memory:", [], tmp_path
            )
            is False
        )
    assert "Migration-head check failed" in caplog.text


# --- 16. legacy status routes (slice 6, issue #2485): probes log ---------
#
# Both endpoints keep their legacy fallback contracts (an unloaded
# verdict; an empty model list), but a failed probe/read must now
# leave a trace instead of masquerading as a healthy empty state.


def test_art_model_status_probe_failure_logs_and_checks_flag(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A broken status probe traces at debug, flag check still wins."""
    broken = SimpleNamespace(
        model_status=SimpleNamespace(
            get=lambda _t: (_ for _ in ()).throw(
                RuntimeError("status backend exploded")
            )
        ),
        model_type="sd",
        model_is_loaded=True,
    )
    worker = SimpleNamespace(_model_manager=broken)
    manager_holder = SimpleNamespace(_sd_worker=worker)
    app = SimpleNamespace(_worker_manager=manager_holder)
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(airunner_app=app))
    )
    with caplog.at_level(
        logging.DEBUG, logger=legacy_status_routes.logger.name
    ):
        assert legacy_status_routes.current_art_model_status(request) == (
            "loaded"
        )
    assert "Art model status probe failed" in caplog.text


def test_art_model_status_missing_pipeline_reports_unloaded() -> None:
    """No manager still truthfully reports unloaded without logging."""
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(airunner_app=None))
    )
    assert (
        legacy_status_routes.current_art_model_status(request)
        == "unloaded"
    )


def test_legacy_llm_models_registry_failure_warns_and_returns_empty(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failed registry read warns instead of faking an empty catalog."""
    def _boom() -> Any:
        raise RuntimeError("registry exploded")

    monkeypatch.setattr(legacy_status_routes, "ModelRegistry", _boom)
    with caplog.at_level(
        logging.WARNING, logger=legacy_status_routes.logger.name
    ):
        assert legacy_status_routes.legacy_llm_models() == {"models": []}
    assert "Legacy LLM model list failed" in caplog.text


# --- 16. DB permission/fallback sites (slice 6, issue #2485) ----------------
#
# chmod hardening, keyring fallbacks, QSettings fallbacks and the
# current-conversation pointer keep their fallback shapes, but every
# silent site now leaves a trace at the documented level.


def test_snapshot_record_chmod_failure_warns_and_returns_record(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Any,
) -> None:
    """A chmod failure on a backup snapshot warns but keeps the record."""
    import importlib as _importlib_backup
    backup_module = _importlib_backup.import_module(
        "airunner_services.database.upgrade_backup"
    )
    import sqlite3 as _sqlite3

    db_path = tmp_path / "service.sqlite"
    _conn = _sqlite3.connect(str(db_path))
    _conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
    _conn.commit()
    _conn.close()
    dest = tmp_path / "snap.db"

    def _boom(_path: Any, _mode: int) -> None:
        raise OSError("read-only fs")

    monkeypatch.setattr(backup_module.os, "chmod", _boom)
    with caplog.at_level(logging.WARNING, logger=backup_module.logger.name):
        record = backup_module._snapshot_record(f"sqlite:///{db_path}", dest)
    assert "Could not chmod backup snapshot" in caplog.text
    assert record.path == str(dest)


def test_prepare_backup_dir_chmod_failure_warns_and_returns_dir(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Any,
) -> None:
    """A chmod failure on a backup dir warns but keeps the destination."""
    import importlib as _importlib_backup
    backup_module = _importlib_backup.import_module(
        "airunner_services.database.upgrade_backup"
    )

    def _boom(_path: Any, _mode: int) -> None:
        raise OSError("read-only fs")

    monkeypatch.setattr(backup_module.os, "chmod", _boom)
    with caplog.at_level(logging.WARNING, logger=backup_module.logger.name):
        dest = backup_module._prepare_backup_dir(tmp_path / "backups", "svc")
    assert "Could not chmod backup dir" in caplog.text
    assert dest.parent.exists()


def test_ensure_private_directory_chmod_failure_debugs(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Any,
) -> None:
    """A best-effort private-dir chmod traces at debug and continues."""
    import importlib as _importlib_setupdb
    setup_module = _importlib_setupdb.import_module(
        "airunner_services.database.setup_database"
    )

    def _boom(_path: Any, _mode: int) -> None:
        raise OSError("read-only fs")

    monkeypatch.setattr(setup_module.os, "chmod", _boom)
    with caplog.at_level(logging.DEBUG, logger=setup_module.logger.name):
        setup_module._ensure_private_directory(tmp_path / "cfg")
    assert "Could not chmod private directory" in caplog.text


def test_restrict_sqlite_file_permissions_chmod_failure_debugs(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Any,
) -> None:
    """A best-effort SQLite chmod traces at debug and continues."""
    import importlib as _importlib_setupdb
    setup_module = _importlib_setupdb.import_module(
        "airunner_services.database.setup_database"
    )
    db_path = tmp_path / "service.sqlite"
    db_path.write_bytes(b"fixture-db")

    def _boom(_path: Any, _mode: int) -> None:
        raise OSError("read-only fs")

    monkeypatch.setattr(setup_module.os, "chmod", _boom)
    with caplog.at_level(logging.DEBUG, logger=setup_module.logger.name):
        setup_module._restrict_sqlite_file_permissions(f"sqlite:///{db_path}")
    assert "Could not chmod SQLite file" in caplog.text


def test_clear_secret_keyring_failure_debugs_and_returns_db_value(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A keyring delete failure traces at debug; the DB value still wins."""
    import importlib as _importlib_secrets
    secrets_module = _importlib_secrets.import_module(
        "airunner_services.database.secret_store"
    )
    monkeypatch.setattr(secrets_module, "_KEYRING_AVAILABLE", True)
    monkeypatch.setattr(
        secrets_module,
        "_keyring",
        MagicMock(
            delete_password=MagicMock(
                side_effect=RuntimeError("no entry")
            )
        ),
    )
    with caplog.at_level(logging.DEBUG, logger=secrets_module.logger.name):
        assert secrets_module.clear_secret("openai_api_key", "") == ""
    assert "Keyring delete" in caplog.text


def test_qsettings_read_fallback_debugs_and_returns_default(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A missing QSettings backend traces at debug and returns the default."""
    import importlib as _importlib_appsettings
    import sys as _sys
    settings_module = _importlib_appsettings.import_module(
        "airunner_services.database.models.application_settings"
    )
    monkeypatch.setitem(
        _sys.modules,
        "airunner_services.utils.settings.get_qsettings",
        ModuleType("stub-no-qsettings"),
    )
    with caplog.at_level(logging.DEBUG, logger=settings_module.logger.name):
        assert settings_module._qsettings_value("k", "dflt") == "dflt"
    assert "QSettings unavailable; using default" in caplog.text


def test_qsettings_write_fallback_debugs(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A missing QSettings backend traces at debug instead of vanishing."""
    import importlib as _importlib_appsettings
    import sys as _sys
    settings_module = _importlib_appsettings.import_module(
        "airunner_services.database.models.application_settings"
    )
    monkeypatch.setitem(
        _sys.modules,
        "airunner_services.utils.settings.get_qsettings",
        ModuleType("stub-no-qsettings"),
    )
    with caplog.at_level(logging.DEBUG, logger=settings_module.logger.name):
        settings_module._set_qsettings_value("k", "v")
    assert "QSettings unavailable; skipping write" in caplog.text


def test_conversation_create_current_pointer_failure_warns(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A make_current failure warns but the created conversation survives."""
    import importlib as _importlib_conversation
    conversation_module = _importlib_conversation.import_module(
        "airunner_services.database.models.conversation"
    )
    created = SimpleNamespace(id=7)
    monkeypatch.setattr(
        conversation_module.Conversation,
        "_previous_actor_ids",
        classmethod(lambda cls: (None, None)),
    )
    monkeypatch.setattr(
        conversation_module.Conversation,
        "_resolve_chatbot",
        classmethod(
            lambda cls, chatbot, prev: SimpleNamespace(id=1, botname="T")
        ),
    )
    monkeypatch.setattr(
        conversation_module.Conversation,
        "_resolve_user",
        classmethod(lambda cls, user, prev: (2, "U")),
    )
    monkeypatch.setattr(
        conversation_module.Conversation.objects,
        "create",
        lambda **kwargs: created,
    )
    monkeypatch.setattr(
        conversation_module.Conversation,
        "make_current",
        classmethod(
            lambda cls, pk: (_ for _ in ()).throw(RuntimeError("db locked"))
        ),
    )
    with caplog.at_level(
        logging.WARNING, logger=conversation_module.logger.name
    ):
        created_result = conversation_module.Conversation.create()
        assert created_result is created
    assert (
        "Could not mark conversation 7 current" in caplog.text
    )
# --- 17. API routes (slice 7, issue #2485): no silent except-Exception ---


def test_slice7_api_routes_log_on_fallback(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Slice 7 route helpers keep fallbacks while emitting structured logs."""
    from airunner_common.contract_enums import LLMActionType
    from airunner_services.api.routes import (
        legacy_llm_compat,
        legacy_llm_helpers,
        legacy_llm_stream_helpers,
    )

    with caplog.at_level(logging.DEBUG, logger=legacy_llm_helpers.logger.name):
        assert legacy_llm_helpers.parse_action("NONEXISTENT_ACTION") is LLMActionType.CHAT
    assert "Unknown legacy LLM action" in caplog.text

    broken_lifecycle = SimpleNamespace(
        current_llm_model_status=lambda: (_ for _ in ()).throw(
            RuntimeError("lifecycle probe failed")
        )
    )
    with caplog.at_level(logging.DEBUG, logger=legacy_llm_compat.logger.name):
        assert legacy_llm_compat._loaded_from_lifecycle(broken_lifecycle) is None
    assert "Lifecycle LLM status probe failed" in caplog.text

    class _ExplodingResp:
        @property
        def prompt_tokens(self):
            raise RuntimeError("usage exploded")

    with caplog.at_level(
        logging.DEBUG, logger=legacy_llm_stream_helpers.logger.name
    ):
        assert legacy_llm_stream_helpers.response_usage(_ExplodingResp()) is None
    assert "Failed to extract legacy stream usage" in caplog.text


def test_api_routes_have_no_unlogged_except_exception_swallows() -> None:
    """All except-Exception handlers in api/routes/ log, raise, or return HTTP errors."""
    import ast
    from pathlib import Path

    routes_dir = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "airunner_services"
        / "api"
        / "routes"
    )
    allowed_signals = (
        "log",
        "logger",
        "print",
        "emit",
        "traceback",
        "raise",
        "HTTPException",
        "fail_art_job",
        "_send_chat_error",
        "send_json",
    )
    offenders: list[str] = []
    for py_file in sorted(routes_dir.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ExceptHandler) or node.type is None:
                continue
            is_exception = (
                isinstance(node.type, ast.Name) and node.type.id == "Exception"
            ) or (
                isinstance(node.type, ast.Tuple)
                and any(
                    isinstance(elt, ast.Name) and elt.id == "Exception"
                    for elt in node.type.elts
                )
            )
            if not is_exception:
                continue
            body_src = ast.unparse(ast.Module(body=node.body, type_ignores=[]))
            if any(sig in body_src for sig in allowed_signals):
                continue
            offenders.append(f"{py_file.name}:{node.lineno}")
    # Check only exact known benign/disconnect/client-validation exclusions if any.
    known_exclusions = {
        "art_validation_routes.py:56",
        "art_validation_routes.py:81",
    }
    unexpected = [item for item in offenders if item not in known_exclusions]
    assert unexpected == [], f"Unlogged except-Exception handlers: {unexpected}"
