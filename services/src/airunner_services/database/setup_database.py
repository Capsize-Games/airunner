import json
import logging
import os
import re
import threading
from alembic.config import Config
from alembic import command
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from pathlib import Path
from sqlalchemy import inspect
from sqlalchemy.orm import sessionmaker

from airunner_common.settings import AIRUNNER_BASE_PATH
from airunner_common.settings import AIRUNNER_DB_URL as DEFAULT_AIRUNNER_DB_URL
from airunner_services.database.db.engine import create_configured_engine
from airunner_services.database.upgrade_backup import (
    maybe_backup_before_upgrade,
)

logger = logging.getLogger(__name__)


_SETUP_LOCK = threading.Lock()
_COMPLETED_SETUP_URLS: set[str] = set()


def _ensure_private_directory(path: str | Path) -> None:
    """Create one directory with best-effort user-only permissions."""
    os.makedirs(path, exist_ok=True, mode=0o700)
    try:
        os.chmod(path, 0o700)
    except OSError as exc:
        logger.debug("Could not chmod private directory %s: %s", path, exc)


def _default_db_url() -> str:
    """Return the configured database URL with a fresh env lookup."""
    return os.environ.get("AIRUNNER_DATABASE_URL") or DEFAULT_AIRUNNER_DB_URL


def _extract_search_path_schema(db_url: str) -> str | None:
    try:
        from sqlalchemy.engine import make_url

        url = make_url(db_url)
        options = (dict(url.query or {}).get("options") or "").strip()
        if not options:
            return None
        match = re.search(r"(?:^|\s)-csearch_path=([^\s]+)", options)
        if not match:
            return None
        return match.group(1)
    except Exception as exc:
        # Best-effort parse (issue #2485): callers treat None as "no
        # tenant", so log the unexpected parse failure instead of
        # silently ignoring a malformed database URL.
        logger.debug("Could not parse search_path schema from DB URL: %s", exc)
        return None


def _ensure_sqlite_parent_dir(db_url: str) -> None:
    if not db_url.startswith("sqlite:///"):
        return

    db_path = db_url.replace("sqlite:///", "", 1)
    db_dir = os.path.dirname(db_path)
    if db_dir:
        _ensure_private_directory(db_dir)


def _restrict_sqlite_file_permissions(db_url: str) -> None:
    """Best-effort chmod 0600 on the SQLite database file.

    Defense in depth for API keys stored at rest: only the owning user may
    read the database file.
    """
    if not db_url.startswith("sqlite:///"):
        return
    db_path = db_url.replace("sqlite:///", "", 1)
    try:
        os.chmod(db_path, 0o600)
    except OSError as exc:
        logger.debug("Could not chmod SQLite file %s: %s", db_path, exc)


def _use_setup_cache() -> bool:
    """Return whether repeated setup calls should be skipped."""
    return os.environ.get("AIRUNNER_DISABLE_DB_SETUP_CACHE", "0") != "1"


def _version_locations(base: Path, alembic_dir: Path) -> list[Path]:
    """Return the migration version directories for core."""
    return [alembic_dir / "versions"]


def _migration_heads_cache_path() -> Path:
    """Return the on-disk cache path for discovered migration heads."""
    cache_dir = Path(AIRUNNER_BASE_PATH) / "data"
    _ensure_private_directory(cache_dir)
    return cache_dir / "migration_heads.json"


def _migration_signature(
    version_locations: list[Path],
    base: Path,
) -> str:
    """Return a stable signature for all migration files on disk.

    The signature hashes file contents, not just mtime+size: a
    same-size rewrite with a preserved mtime must still invalidate the
    cache, otherwise a stale heads entry could skip needed migrations.
    """
    import hashlib

    parts: list[str] = []
    for version_dir in version_locations:
        if not version_dir.exists():
            continue
        for migration_file in sorted(version_dir.glob("*.py")):
            relative_path = migration_file.relative_to(base)
            digest = hashlib.sha256(
                migration_file.read_bytes()
            ).hexdigest()[:32]
            parts.append(f"{relative_path}:{digest}")
    return "|".join(parts)


def _read_cached_migration_heads(signature: str) -> tuple[str, ...]:
    """Return cached heads when the migration signature is unchanged."""
    cache_path = _migration_heads_cache_path()
    try:
        payload = json.loads(cache_path.read_text(encoding="utf-8"))
    except Exception as exc:
        # Best-effort cache read (issue #2485): a missing or corrupt
        # cache just means the heads are recomputed below.
        logger.debug("Ignoring unreadable migration-heads cache: %s", exc)
        return ()

    if payload.get("signature") != signature:
        return ()
    heads = payload.get("heads") or []
    return tuple(sorted(str(head) for head in heads))


def _write_cached_migration_heads(
    signature: str,
    heads: tuple[str, ...],
) -> None:
    """Persist the discovered heads for the current migration signature."""
    cache_path = _migration_heads_cache_path()
    payload = {
        "signature": signature,
        "heads": list(heads),
    }
    cache_path.write_text(json.dumps(payload), encoding="utf-8")


def _expected_migration_heads(alembic_cfg: Config) -> tuple[str, ...]:
    """Return the sorted Alembic heads for the configured scripts."""
    script_dir = ScriptDirectory.from_config(alembic_cfg)
    return tuple(sorted(script_dir.get_heads()))


def _cached_expected_migration_heads(
    alembic_cfg: Config,
    version_locations: list[Path],
    base: Path,
) -> tuple[str, ...]:
    """Return expected heads, using a persistent cache when possible."""
    signature = _migration_signature(version_locations, base)
    cached_heads = _read_cached_migration_heads(signature)
    if cached_heads:
        return cached_heads

    expected_heads = _expected_migration_heads(alembic_cfg)
    if expected_heads:
        _write_cached_migration_heads(signature, expected_heads)
    return expected_heads


def _current_database_heads(
    target_db_url: str, connect_args: dict | None = None
) -> tuple[str, ...]:
    """Return the sorted migration heads currently recorded in the DB."""
    engine = create_configured_engine(
        target_db_url, connect_args=dict(connect_args or {})
    )
    try:
        with engine.connect() as connection:
            context = MigrationContext.configure(connection)
            return tuple(sorted(context.get_current_heads()))
    finally:
        engine.dispose()


def _database_is_at_head(
    alembic_cfg: Config,
    target_db_url: str,
    version_locations: list[Path],
    base: Path,
    connect_args: dict | None = None,
) -> bool:
    """Return whether the database already matches the latest heads."""
    try:
        expected_heads = _cached_expected_migration_heads(
            alembic_cfg,
            version_locations,
            base,
        )
        if not expected_heads:
            return False
        current_heads = _current_database_heads(target_db_url, connect_args)
        return current_heads == expected_heads
    except Exception as exc:
        # Fail closed toward the upgrade path (issue #2485): an
        # unreadable head state runs migrations instead of skipping
        # them, but the unexpected failure must leave a trace.
        logger.warning(
            "Migration-head check failed; running upgrade path: %s",
            exc,
            exc_info=True,
        )
        return False


def _core_startup_models() -> tuple[type[object], ...]:
    """Return singleton models required for safe GUI startup."""
    from airunner_services.database.models.application_settings import (
        ApplicationSettings,
    )
    from airunner_services.database.models.path_settings import PathSettings

    return (PathSettings, ApplicationSettings)


def _ensure_startup_rows(engine) -> None:
    """Create default singleton rows required during startup."""
    Session = sessionmaker(bind=engine)
    with Session() as session:
        created = False
        for model in _core_startup_models():
            if session.query(model).first() is None:
                session.add(model())
                created = True
        if created:
            session.commit()


def _repair_application_schema(
    target_db_url: str, connect_args: dict | None = None
) -> None:
    """Ensure core application tables exist even on pristine databases."""
    import airunner_services.database.models as model_module
    from airunner_services.database.base import Base

    # Collect all model classes exported from the models package.
    _model_classes = [
        getattr(model_module, name)
        for name in model_module.__all__
        if hasattr(getattr(model_module, name), "__tablename__")
    ]

    engine = create_configured_engine(
        target_db_url, connect_args=dict(connect_args or {})
    )
    try:
        existing_tables = set(inspect(engine).get_table_names())
        missing_tables = [
            model.__table__
            for model in _model_classes
            if model.__tablename__ not in existing_tables
        ]
        if missing_tables:
            Base.metadata.create_all(
                bind=engine,
                tables=missing_tables,
                checkfirst=True,
            )
        _ensure_startup_rows(engine)
    finally:
        engine.dispose()


def setup_database(
    db_url: str | None = None,
    connect_args: dict | None = None,
) -> None:
    """Ensure the configured database schema and startup rows are ready."""
    target_db_url = db_url or _default_db_url()
    _ensure_sqlite_parent_dir(target_db_url)

    if _use_setup_cache() and target_db_url in _COMPLETED_SETUP_URLS:
        _restrict_sqlite_file_permissions(target_db_url)
        return

    base = Path(os.path.dirname(os.path.realpath(__file__)))
    alembic_file = base / "alembic.ini"
    alembic_dir = base / "alembic"
    with _SETUP_LOCK:
        if _use_setup_cache() and target_db_url in _COMPLETED_SETUP_URLS:
            return

        alembic_cfg, version_locations = _build_alembic_config(
            alembic_file, alembic_dir, base, target_db_url, connect_args
        )

        if _database_is_at_head(
            alembic_cfg,
            target_db_url,
            version_locations,
            base,
            connect_args,
        ):
            _repair_application_schema(target_db_url, connect_args)
            _restrict_sqlite_file_permissions(target_db_url)
            if _use_setup_cache():
                _COMPLETED_SETUP_URLS.add(target_db_url)
            return

        _run_migration_upgrade(alembic_cfg, target_db_url, db_url)

        _repair_application_schema(target_db_url, connect_args)
        _restrict_sqlite_file_permissions(target_db_url)

        if _use_setup_cache():
            _COMPLETED_SETUP_URLS.add(target_db_url)


def _build_alembic_config(
    alembic_file, alembic_dir, base, target_db_url, connect_args
):
    """Build the alembic config for one database URL.

    Returns:
        The config and its version locations.
    """
    alembic_cfg = Config(alembic_file)
    alembic_cfg.set_main_option("script_location", str(alembic_dir))
    version_locations = _version_locations(base, alembic_dir)

    # Allow extensions to ship their own migrations.
    try:
        alembic_cfg.set_main_option(
            "version_locations",
            os.pathsep.join(str(path) for path in version_locations),
        )
    except Exception as exc:
        # Best-effort option (issue #2485): the default script location
        # still applies, but a rejected value must leave a trace.
        logger.debug("Could not set Alembic version_locations: %s", exc)

    # Alembic's Config wraps ConfigParser which treats '%' as interpolation.
    # SQLAlchemy URLs may contain percent-encoded sequences (e.g. %3D) when
    # we add Postgres connection options like search_path.
    safe_url = target_db_url.replace("%", "%%")
    alembic_cfg.set_main_option("sqlalchemy.url", safe_url)
    # In-memory only: driver secrets for env.py (never written to disk).
    alembic_cfg.attributes["connect_args"] = dict(connect_args or {})
    return alembic_cfg, version_locations


def _run_migration_upgrade(alembic_cfg, target_db_url, db_url) -> None:
    """Run the alembic upgrade with tenant and migration-flag setup."""
    # Alembic's EnvironmentContext installs a proxy into modules that
    # register themselves via create_module_class_proxy(). Importing
    # alembic.context up-front ensures it has registered before env.py runs.
    import alembic.context  # noqa: F401

    old_flag = os.environ.get("AIRUNNER_MIGRATION_RUNNING")
    os.environ["AIRUNNER_MIGRATION_RUNNING"] = "1"

    tenant_token = None
    if db_url:
        schema = _extract_search_path_schema(db_url)
        if schema:
            prefix = (
                os.environ.get("AIRUNNER_TENANT_SCHEMA_PREFIX")
                or "tenant_"
            )
            raw_tenant = (
                schema[len(prefix) :]
                if schema.startswith(prefix)
                else schema
            )
            try:
                from airunner_services.data.tenant import set_tenant_key

                tenant_token = set_tenant_key(raw_tenant)
            except Exception as exc:
                # Best-effort tenant context (issue #2485): the upgrade
                # still runs without it, but the failure must not vanish.
                logger.debug("Could not set migration tenant key: %s", exc)
                tenant_token = None

    try:
        # P07: snapshot first so a failed migration is recoverable.
        maybe_backup_before_upgrade(target_db_url)
        command.upgrade(alembic_cfg, "heads")
    finally:
        if tenant_token is not None:
            try:
                from airunner_services.data.tenant import reset_tenant_key

                reset_tenant_key(tenant_token)
            except Exception as exc:
                # Teardown is best-effort (issue #2485): the migration
                # result stands, but the reset failure must not vanish.
                logger.debug("Could not reset migration tenant key: %s", exc)

        if old_flag is None:
            os.environ.pop("AIRUNNER_MIGRATION_RUNNING", None)
        else:
            os.environ["AIRUNNER_MIGRATION_RUNNING"] = old_flag
