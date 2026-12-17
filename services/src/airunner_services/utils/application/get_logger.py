"""Service-owned re-export of the shared AIRunner logger factory.

The canonical implementation lives in :mod:`airunner_common.get_logger`
(issue #2050). This module is a thin shim that also registers the
services-specific ``PathSettings``-based log base path resolver so file
logging continues to honour the user-configured ``base_path``.
"""

from __future__ import annotations

from airunner_common.get_logger import Logger
from airunner_common.get_logger import get_logger
from airunner_common.get_logger import set_log_base_path_resolver


def _path_settings_resolver() -> str:
    """Return the user-configured persistent log base path.

    Reads the ``path_settings`` table with SQLAlchemy Core so invoking the
    logger during package imports never triggers premature ORM mapper
    configuration before sibling relationship targets are imported.
    """
    from sqlalchemy import select

    from airunner_services.database.models.path_settings import PathSettings
    from airunner_services.database.session import session_scope

    stmt = select(PathSettings.__table__.c.base_path).limit(1)
    with session_scope() as session:
        base_path = session.execute(stmt).scalar_one_or_none()
    if base_path:
        return str(base_path)
    raise ValueError("PathSettings has no base_path")


set_log_base_path_resolver(_path_settings_resolver)


__all__ = ["Logger", "get_logger", "set_log_base_path_resolver"]
