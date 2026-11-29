"""Helpers for resolving the live AIRunner API reference."""

from __future__ import annotations

from typing import Any

from airunner_common.settings import AIRUNNER_LOG_LEVEL
from airunner_services.utils.application.get_logger import get_logger

logger = get_logger(__name__, AIRUNNER_LOG_LEVEL)


def api_from_qt_application() -> Any:
    """Compatibility shim for callers expecting the pre-split helper name."""
    return peek_registered_api()


def peek_registered_api() -> Any:
    """Return the registered service API without creating one."""
    try:
        from airunner_services.api.runtime import get_api

        return get_api(create_if_missing=False)
    except Exception as exc:
        # A peek that finds no registry is normal; log at debug so a
        # genuinely broken registry still leaves a trace (issue #2485).
        logger.debug("Service API not registered; returning None: %s", exc)
        return None


def resolve_live_api_reference() -> Any:
    """Return the registered service API reference when one exists."""
    return peek_registered_api()