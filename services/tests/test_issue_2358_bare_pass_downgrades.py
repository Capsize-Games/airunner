"""Lock for GitHub issue Capsize-Games/airunner#2358.

Bare ``pass`` downgrades silently left destructive upgrades unrecoverable:
rolling back dropped tables/columns was a no-op while the data was gone.

This module covers the nine migrations named in the issue:

- Destructive upgrades (drop table/column with per-row data at stake)
  must reject downgrade with ``RuntimeError`` naming the lost object and
  the pre-upgrade-backup recovery path, without mutating the database.
  Recreating an empty table/column would fabricate recovery, so
  irreversibility is the correct downgrade for these.
- Verified historical no-op markers (upgrade changed no schema or data)
  keep a documented no-op downgrade, which round-trips safely.

Happy path: reversible revisions upgrade/downgrade/upgrade on scratch
SQLite without schema or data drift. Sad path: irreversible downgrades
raise and leave the upgraded database untouched. Bad path: out-of-order
calls (downgrade before upgrade, repeated downgrades) still refuse
without mutation, and a static scan rejects any regression to an
undocumented bare ``pass``.
"""

from __future__ import annotations

import ast
import importlib
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

_VERSIONS_DIR = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "airunner_services"
    / "database"
    / "alembic"
    / "versions"
)

# (module stem, dropped-object token that must appear in the error).
# Order matches issue #2358's list.
_IRREVERSIBLE = [
    ("2d6569089de6_remove_tts_settings", "tts_settings"),
    ("3b1030ac9b9c_remove_splitter_settings", "splitter_settings"),
    ("50e125c2e188_remove_window_settings", "window_settings"),
    ("7e840c47b899_remove_tab_table", "tabs"),
    (
        "9d76c1e50d8f_remove_enabled_col_from_rag_settings",
        "rag_settings",
    ),
    (
        "b96406b64944_remove_bot_mood_and_bot_mood_emoji_",
        "bot_mood",
    ),
    ("c42b9a3d807a_remove_nsfw", "application_settings"),
]

_REVERSIBLE_NOOP = [
    "5dbbe8800572_add_tabs_table",
    "c0f6743e26e9_better_splitter_handling",
]

_NINE = [stem for stem, _ in _IRREVERSIBLE] + _REVERSIBLE_NOOP

# Legacy schema each destructive upgrade expects to find, as DDL for a
# minimal scratch table (id + the dropped column where applicable).
_LEGACY_DDL = {
    "2d6569089de6_remove_tts_settings": (
        "CREATE TABLE tts_settings (id INTEGER PRIMARY KEY, value TEXT)",
        "tts_settings",
    ),
    "3b1030ac9b9c_remove_splitter_settings": (
        "CREATE TABLE splitter_settings (id INTEGER PRIMARY KEY, value TEXT)",
        "splitter_settings",
    ),
    "50e125c2e188_remove_window_settings": (
        "CREATE TABLE window_settings (id INTEGER PRIMARY KEY, value TEXT)",
        "window_settings",
    ),
    "7e840c47b899_remove_tab_table": (
        "CREATE TABLE tabs (id INTEGER PRIMARY KEY, value TEXT)",
        "tabs",
    ),
    "9d76c1e50d8f_remove_enabled_col_from_rag_settings": (
        "CREATE TABLE rag_settings "
        "(id INTEGER PRIMARY KEY, enabled BOOLEAN)",
        "rag_settings",
    ),
    "b96406b64944_remove_bot_mood_and_bot_mood_emoji_": (
        "CREATE TABLE conversations "
        "(id INTEGER PRIMARY KEY, bot_mood VARCHAR)",
        "conversations",
    ),
    "c42b9a3d807a_remove_nsfw": (
        "CREATE TABLE application_settings (id INTEGER PRIMARY KEY, "
        "show_nsfw_warning BOOLEAN, nsfw_filter BOOLEAN)",
        "application_settings",
    ),
}


def _load(stem: str) -> Any:
    return importlib.import_module(
        f"airunner_services.database.alembic.versions.{stem}"
    )


def _engine(tmp_path: Path, name: str) -> sa.Engine:
    return sa.create_engine(f"sqlite:///{tmp_path / name}")


def _seed_sentinel(connection: sa.Connection) -> None:
    connection.execute(
        sa.text("CREATE TABLE sentinel (id INTEGER PRIMARY KEY, value TEXT)")
    )
    connection.execute(sa.text("INSERT INTO sentinel VALUES (1, 'keep')"))


def _snapshot(connection: sa.Connection) -> tuple[tuple[str, ...], dict]:
    inspector = sa.inspect(connection)
    tables = tuple(sorted(inspector.get_table_names()))
    columns = {
        table: tuple(
            column["name"] for column in inspector.get_columns(table)
        )
        for table in tables
    }
    return tables, columns


def _run(connection: sa.Connection, fn: Any) -> None:
    operations = MigrationContext.configure(connection)
    with Operations.context(operations):
        fn()


# --- happy: reversible no-ops round-trip on a scratch DB -------------------


@pytest.mark.parametrize("stem", _REVERSIBLE_NOOP)
def test_noop_revision_round_trip_preserves_schema_and_data(
    tmp_path: Path, stem: str
) -> None:
    """Upgrade/downgrade/upgrade leaves schema and sentinel rows intact."""
    engine = _engine(tmp_path, "noop-roundtrip.db")
    module = _load(stem)
    try:
        with engine.begin() as connection:
            _seed_sentinel(connection)
        with engine.connect() as connection:
            before = _snapshot(connection)
            _run(connection, module.upgrade)
            mid = _snapshot(connection)
            assert mid == before
            _run(connection, module.downgrade)
            assert _snapshot(connection) == before
            _run(connection, module.upgrade)
            assert _snapshot(connection) == before
            assert connection.execute(
                sa.text("SELECT id, value FROM sentinel")
            ).all() == [(1, "keep")]
    finally:
        engine.dispose()


# --- sad: irreversible downgrades raise before any mutation ----------------


@pytest.mark.parametrize(("stem", "token"), _IRREVERSIBLE)
def test_irreversible_downgrade_raises_without_mutation(
    tmp_path: Path, stem: str, token: str
) -> None:
    """Each destructive downgrade refuses and names what was lost."""
    engine = _engine(tmp_path, "irreversible.db")
    module = _load(stem)
    try:
        with engine.begin() as connection:
            _seed_sentinel(connection)
        with engine.connect() as connection:
            before = _snapshot(connection)
            with pytest.raises(
                RuntimeError, match="Restore a pre-upgrade database backup"
            ) as exc_info:
                _run(connection, module.downgrade)
            assert token in str(exc_info.value)
            assert _snapshot(connection) == before
    finally:
        engine.dispose()


# Column the upgrade drops, for drop-column revisions. Drop-table
# revisions expect the whole table to be gone after upgrade.
_DROPPED_COLUMN = {
    "9d76c1e50d8f_remove_enabled_col_from_rag_settings": (
        "rag_settings",
        "enabled",
    ),
    "b96406b64944_remove_bot_mood_and_bot_mood_emoji_": (
        "conversations",
        "bot_mood",
    ),
    "c42b9a3d807a_remove_nsfw": (
        "application_settings",
        "nsfw_filter",
    ),
}


@pytest.mark.parametrize(("stem", "token"), _IRREVERSIBLE)
def test_destructive_upgrade_drops_then_downgrade_refuses(
    tmp_path: Path, stem: str, token: str
) -> None:
    """Upgrade performs the drop; a later downgrade still cannot undo it."""
    ddl, table = _LEGACY_DDL[stem]
    engine = _engine(tmp_path, "drop-then-refuse.db")
    module = _load(stem)
    try:
        with engine.begin() as connection:
            _seed_sentinel(connection)
            connection.execute(sa.text(ddl))
        with engine.connect() as connection:
            assert table in sa.inspect(connection).get_table_names()
            _run(connection, module.upgrade)
            if stem in _DROPPED_COLUMN:
                column_table, dropped = _DROPPED_COLUMN[stem]
                remaining = {
                    c["name"]
                    for c in sa.inspect(connection).get_columns(
                        column_table
                    )
                }
                assert dropped not in remaining
            else:
                assert table not in sa.inspect(
                    connection
                ).get_table_names()
            before = _snapshot(connection)
            with pytest.raises(
                RuntimeError, match="Restore a pre-upgrade database backup"
            ) as exc_info:
                _run(connection, module.downgrade)
            assert token in str(exc_info.value)
            assert _snapshot(connection) == before
    finally:
        engine.dispose()


# --- bad: out-of-order / repeated calls never mutate -----------------------


@pytest.mark.parametrize(("stem", "token"), _IRREVERSIBLE)
def test_downgrade_before_upgrade_still_refuses(
    tmp_path: Path, stem: str, token: str
) -> None:
    """Downgrading a DB that was never upgraded refuses in place.

    An out-of-order ``alembic downgrade`` must not fabricate the dropped
    object or otherwise mutate the pre-upgrade database.
    """
    module = _load(stem)
    engine = _engine(tmp_path, "out-of-order.db")
    try:
        with engine.begin() as connection:
            _seed_sentinel(connection)
            # Simulate a pre-upgrade database still holding legacy data.
            connection.execute(sa.text(_LEGACY_DDL[stem][0]))
        with engine.connect() as connection:
            before = _snapshot(connection)
            with pytest.raises(
                RuntimeError, match="Restore a pre-upgrade database backup"
            ):
                _run(connection, module.downgrade)
            assert _snapshot(connection) == before
    finally:
        engine.dispose()


@pytest.mark.parametrize(("stem", "token"), _IRREVERSIBLE)
def test_repeated_downgrade_raises_twice_without_mutation(
    tmp_path: Path, stem: str, token: str
) -> None:
    """A second downgrade attempt does not succeed after the first."""
    module = _load(stem)
    engine = _engine(tmp_path, "double-downgrade.db")
    try:
        with engine.begin() as connection:
            _seed_sentinel(connection)
        with engine.connect() as connection:
            before = _snapshot(connection)
            for _ in range(2):
                with pytest.raises(
                    RuntimeError,
                    match="Restore a pre-upgrade database backup",
                ) as exc_info:
                    _run(connection, module.downgrade)
                assert token in str(exc_info.value)
                assert _snapshot(connection) == before
    finally:
        engine.dispose()


@pytest.mark.parametrize("stem", _REVERSIBLE_NOOP)
def test_noop_repeated_cycles_are_stable(
    tmp_path: Path, stem: str
) -> None:
    """Repeated no-op cycles in either order remain harmless."""
    module = _load(stem)
    engine = _engine(tmp_path, "noop-cycles.db")
    try:
        with engine.begin() as connection:
            _seed_sentinel(connection)
        with engine.connect() as connection:
            before = _snapshot(connection)
            for _ in range(2):
                _run(connection, module.upgrade)
                _run(connection, module.downgrade)
            assert _snapshot(connection) == before
            _run(connection, module.downgrade)
            _run(connection, module.upgrade)
            assert _snapshot(connection) == before
    finally:
        engine.dispose()


# --- static lock: no undocumented bare pass may return ---------------------


def _function(path: Path, name: str) -> ast.FunctionDef:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"{path.name}: no {name} function")


def _body_kinds(node: ast.FunctionDef) -> tuple[str, ...]:
    statements = [
        item
        for item in node.body
        if not (
            isinstance(item, ast.Expr)
            and isinstance(item.value, ast.Constant)
            and isinstance(item.value.value, str)
        )
    ]
    return tuple(type(item).__name__ for item in statements)


def _docstring(node: ast.FunctionDef) -> str | None:
    if (
        node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
        and isinstance(node.body[0].value.value, str)
    ):
        return node.body[0].value.value
    return None


@pytest.mark.parametrize("stem", _NINE)
def test_no_undocumented_bare_pass_downgrade(stem: str) -> None:
    """Every issue migration either raises or documents its no-op.

    A bare ``pass``/``return`` with no docstring was the original defect;
    it cannot carry the rationale a reviewer needs, so it is rejected.
    """
    path = _VERSIONS_DIR / f"{stem}.py"
    downgrade = _function(path, "downgrade")
    kinds = _body_kinds(downgrade)
    assert kinds in (("Raise",), ("Pass",), ("Return",)), (
        f"{stem}: unexpected downgrade shape {kinds}"
    )
    if kinds == ("Raise",):
        message = ast.get_source_segment(
            path.read_text(encoding="utf-8"), downgrade
        )
        assert message is not None
        assert "Restore a pre-upgrade" in message, (
            f"{stem}: irreversible downgrade omits the backup recovery path"
        )
    else:
        docstring = _docstring(downgrade)
        assert docstring, (
            f"{stem}: no-op downgrade must document why it is reversible"
        )
        upgrade = _function(path, "upgrade")
        assert _body_kinds(upgrade) in (("Pass",), ("Return",)), (
            f"{stem}: downgrade is a no-op but upgrade mutates schema"
        )
