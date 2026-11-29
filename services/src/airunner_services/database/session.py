"""Canonical database session management.

Provides ``session_scope()`` and engine helpers used by the real
ORM layer (``RealBaseManager``).  The api layer uses these
directly; the bridge layer wraps calls through HTTP instead.
"""

from __future__ import annotations

import logging
import os
import re
import threading
from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import pool
from sqlalchemy.orm import Session, scoped_session, sessionmaker

from airunner_services.database.db.engine import create_configured_engine
from airunner_common.settings import AIRUNNER_DB_URL as DEFAULT_AIRUNNER_DB_URL

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# URL helpers
# ---------------------------------------------------------------------------
def _db_url() -> str:
    """Return the active database URL with env overrides applied lazily."""
    return os.environ.get("AIRUNNER_DATABASE_URL") or DEFAULT_AIRUNNER_DB_URL


def _tenancy_mode() -> str:
    return (
        os.environ.get("AIRUNNER_DB_TENANCY", "single") or "single"
    ).strip().lower()


def _is_postgres(url: str) -> bool:
    normalized = (url or "").lower()
    return normalized.startswith("postgresql") or normalized.startswith(
        "postgres"
    )


def _tenant_key() -> str:
    if _tenancy_mode() == "single":
        return "default"
    # Lazy import to avoid circular deps
    from airunner_services.data.tenant import (
        get_tenant_key,
        tenant_schema_for_key,
    )

    return tenant_schema_for_key(get_tenant_key())


def _connection_url_and_args(db_url: str) -> tuple[str, dict]:
    """Split one DB URL into a passwordless URL plus connect args.

    The rendered URL string never embeds the secret; the password
    travels to the driver via ``connect_args`` instead.
    """
    from sqlalchemy.engine import make_url

    url = make_url(db_url)
    connect_args: dict = {}
    if url.password:
        connect_args["password"] = url.password
        url = url.set(password=None)
    return url.render_as_string(hide_password=True), connect_args


def _tenant_db_url(base_url: str, tenant_schema: str) -> str:
    """Build one per-tenant database URL without any embedded secret.

    Existing query parameters (e.g. ``sslmode``) are preserved so the
    tenant URL keeps the base URL's TLS behavior (issue #2446). A
    base-URL ``search_path`` never survives: the tenant schema is
    authoritative for isolation and is appended after any unrelated
    ``-c`` flags.
    """
    from sqlalchemy.engine import make_url
    from sqlalchemy.engine.url import URL

    url = make_url(base_url)
    query = dict(url.query or {})
    existing_options = (query.get("options") or "").strip()
    if existing_options:
        # Both `-csearch_path=x` and `-c search_path=x` spellings count:
        # either would otherwise shadow the tenant schema.
        existing_options = re.sub(
            r"(?:^|\s)-c\s*search_path=[^\s]+", "", existing_options
        ).strip()
        existing_options = re.sub(r"\s+", " ", existing_options)
    search_option = f"-csearch_path={tenant_schema}"
    query["options"] = (
        f"{existing_options} {search_option}".strip()
        if existing_options
        else search_option
    )
    new_url = URL.create(
        drivername=url.drivername,
        username=url.username,
        password=None,
        host=url.host,
        port=url.port,
        database=url.database,
        query=query,
    )
    rendered = new_url.render_as_string(hide_password=True)
    assert url.password is None or url.password not in rendered
    return rendered


def _tenant_connect_args(base_url: str) -> dict:
    """Return driver connect args carrying the base URL password."""
    _, connect_args = _connection_url_and_args(base_url)
    return connect_args


# ---------------------------------------------------------------------------
# Engine / session globals
# ---------------------------------------------------------------------------
_engines: dict[str, object] = {}
_sessions: dict[str, scoped_session] = {}
_migrated_tenants: set[str] = set()
_tenant_lock = threading.Lock()

# PostgreSQL identifiers: at most 63 bytes.  The tenant value is
# interpolated into ``text()`` SQL, so it must match this charset
# exactly -- never pass user input through unvalidated.
_TENANT_RE = re.compile(r"^[A-Za-z0-9_]{1,63}$")


def _validate_tenant_identifier(tenant: str) -> str:
    """Return ``tenant`` when it is safe to interpolate into SQL."""
    if not isinstance(tenant, str) or not _TENANT_RE.match(tenant):
        raise ValueError(
            f"Invalid tenant identifier: {tenant!r}. "
            "Expected 1-63 ASCII letters, digits, or underscores."
        )
    return tenant


def _ensure_sqlite_parent_dir(url: str) -> None:
    if not url.startswith("sqlite:///"):
        return
    db_path = url.replace("sqlite:///", "", 1)
    db_dir = os.path.dirname(db_path)
    if db_dir:
        os.makedirs(db_dir, exist_ok=True)


def _ensure_tenant_ready(tenant: str) -> None:
    if _tenancy_mode() == "single":
        return
    if (os.environ.get("AIRUNNER_MIGRATION_RUNNING") or "").strip() == "1":
        return

    db_url = _db_url()
    if not _is_postgres(db_url):
        return

    # Fail fast on hostile tenants before any engine is created; the
    # adjacent gate below re-validates immediately before interpolation.
    _validate_tenant_identifier(tenant)

    from sqlalchemy import text
    from airunner_services.database.setup_database import (  # noqa: PLC0415
        setup_database,
    )

    with _tenant_lock:
        if tenant in _migrated_tenants:
            return
        clean_url, connect_args = _connection_url_and_args(db_url)
        base_engine = create_configured_engine(
            clean_url,
            poolclass=pool.NullPool,
            connect_args=connect_args,
        )
        with base_engine.begin() as connection:
            # Adjacent gate: ``tenant`` is interpolated into SQL below,
            # so it must pass the allowlist immediately before use.
            _validate_tenant_identifier(tenant)
            connection.execute(
                text(f"CREATE SCHEMA IF NOT EXISTS {tenant}")
            )

        tenant_url = _tenant_db_url(db_url, tenant)
        setup_database(
            db_url=tenant_url, connect_args=_tenant_connect_args(db_url)
        )
        _migrated_tenants.add(tenant)


def _get_engine(tenant: str):
    """Get or create one SQLAlchemy engine."""
    engine_key = tenant
    db_url = _db_url()
    if _tenancy_mode() != "single" and _is_postgres(db_url):
        engine_key = "__shared__"

    if engine_key not in _engines:
        # Passwords never live in the stored URL string; the driver
        # receives them via connect_args.
        db_url, db_connect_args = _connection_url_and_args(db_url)
        _ensure_sqlite_parent_dir(db_url)

        pool_size = int(os.environ.get("AIRUNNER_DB_POOL_SIZE", "20"))
        max_overflow = int(
            os.environ.get("AIRUNNER_DB_MAX_OVERFLOW", "40")
        )
        pool_timeout = int(
            os.environ.get("AIRUNNER_DB_POOL_TIMEOUT", "60")
        )
        pool_recycle = int(
            os.environ.get("AIRUNNER_DB_POOL_RECYCLE", "0")
        )

        engine_kwargs = {
            "pool_pre_ping": True,
            "pool_size": pool_size,
            "max_overflow": max_overflow,
            "pool_timeout": pool_timeout,
        }
        if db_connect_args:
            engine_kwargs["connect_args"] = db_connect_args
        if pool_recycle > 0:
            engine_kwargs["pool_recycle"] = pool_recycle

        _engines[engine_key] = create_configured_engine(
            db_url,
            **engine_kwargs,
        )

    return _engines[engine_key]


def _get_session(tenant: str):
    """Get or create one scoped session factory."""
    if tenant not in _sessions:
        _sessions[tenant] = scoped_session(
            # session_scope() removes its session at exit. Keep loaded ORM
            # fields usable for callers that return read-only records from
            # the scope; otherwise commit expires them and attribute access
            # raises DetachedInstanceError as soon as the session is removed.
            sessionmaker(bind=_get_engine(tenant), expire_on_commit=False)
        )
    return _sessions[tenant]


def reset_engine() -> None:
    """Reset engines and sessions so later calls recreate them."""
    global _engines, _sessions, _migrated_tenants

    for session_factory in list(_sessions.values()):
        try:
            session_factory.remove()
        except Exception as exc:
            # Cleanup is best-effort (issue #2485): a broken session
            # teardown must not abort the reset, but it leaves a trace.
            logger.debug("Session remove failed during reset_engine: %s", exc)
    _sessions = {}

    for engine in list(_engines.values()):
        try:
            engine.dispose()
        except Exception as exc:
            # Cleanup is best-effort (issue #2485): a broken engine
            # teardown must not abort the reset, but it leaves a trace.
            logger.debug("Engine dispose failed during reset_engine: %s", exc)
    _engines = {}
    _migrated_tenants = set()


@contextmanager
def session_scope() -> Iterator[Session]:
    """Provide one transactional scope around a series of operations."""
    tenant = _tenant_key()
    Session = _get_session(tenant)
    session = Session()
    try:
        if _tenancy_mode() != "single" and _is_postgres(_db_url()):
            _ensure_tenant_ready(tenant)

            from sqlalchemy import text

            # Adjacent gate: ``tenant`` is interpolated into SQL below,
            # so it must pass the allowlist immediately before use.
            _validate_tenant_identifier(tenant)
            session.execute(text(f"SET LOCAL search_path TO {tenant}"))
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        Session.remove()


__all__ = ["reset_engine", "session_scope"]
