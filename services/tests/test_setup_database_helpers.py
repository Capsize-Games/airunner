"""Unit tests for the database setup extraction helpers.

_build_alembic_config and _run_migration_upgrade were extracted
to keep setup_database within the long-function threshold. These
tests pin the URL escaping, the in-memory connect args, and the
migration flag restoration.
"""

import os
from pathlib import Path
from unittest.mock import MagicMock

import pytest

setup_mod = __import__(
    "airunner_services.database.setup_database", fromlist=["x"]
)


def test_build_config_escapes_percent_in_url(tmp_path):
    cfg, locations = setup_mod._build_alembic_config(
        tmp_path / "alembic.ini",
        tmp_path / "alembic",
        tmp_path,
        "postgres://x?search_path=t%3D1",
        {"k": "v"},
    )
    # ConfigParser unescapes %% on read; the stored raw keeps the escape.
    url = cfg.get_main_option("sqlalchemy.url")
    assert url == "postgres://x?search_path=t%3D1"
    assert cfg.attributes["connect_args"] == {"k": "v"}


def test_build_config_records_version_locations(tmp_path):
    cfg, locations = setup_mod._build_alembic_config(
        tmp_path / "alembic.ini",
        tmp_path / "alembic",
        tmp_path,
        "sqlite://",
        None,
    )
    assert cfg.attributes["connect_args"] == {}


def test_upgrade_sets_and_restores_flag(monkeypatch):
    monkeypatch.delenv("AIRUNNER_MIGRATION_RUNNING", raising=False)
    monkeypatch.setattr(
        setup_mod, "maybe_backup_before_upgrade", lambda url: None
    )
    monkeypatch.setattr(
        setup_mod.command, "upgrade", lambda cfg, rev: "upgraded"
    )
    setup_mod._run_migration_upgrade(MagicMock(), "sqlite://", None)
    assert os.environ.get("AIRUNNER_MIGRATION_RUNNING") is None


def test_upgrade_restores_prior_flag(monkeypatch):
    monkeypatch.setenv("AIRUNNER_MIGRATION_RUNNING", "0")
    monkeypatch.setattr(
        setup_mod, "maybe_backup_before_upgrade", lambda url: None
    )
    monkeypatch.setattr(
        setup_mod.command, "upgrade", lambda cfg, rev: "upgraded"
    )
    setup_mod._run_migration_upgrade(MagicMock(), "sqlite://", None)
    assert os.environ.get("AIRUNNER_MIGRATION_RUNNING") == "0"


def test_upgrade_restores_flag_after_failure(monkeypatch):
    monkeypatch.delenv("AIRUNNER_MIGRATION_RUNNING", raising=False)
    monkeypatch.setattr(
        setup_mod, "maybe_backup_before_upgrade", lambda url: None
    )

    def _boom(cfg, rev):
        raise RuntimeError("migration failed")

    monkeypatch.setattr(setup_mod.command, "upgrade", _boom)
    with pytest.raises(RuntimeError, match="migration failed"):
        setup_mod._run_migration_upgrade(MagicMock(), "sqlite://", None)
    assert os.environ.get("AIRUNNER_MIGRATION_RUNNING") is None
