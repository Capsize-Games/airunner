"""Launcher for AI Runner's headless service surface.

Services-only entry point (the ``airunner-native`` console script). The
Qt desktop client was removed, so this module only dispatches to the
service-owned headless entry point
(``airunner_services.bin.airunner_headless``). There is no desktop
bootstrap here: no splash screen, no Qt runtime, no component-settings
registration, and no GUI package resolution.
"""

from __future__ import annotations

import os
import sys
from typing import Optional, Sequence

from airunner_common.startup_env import (
    configure_early_torch_allocator_environment,
)


configure_early_torch_allocator_environment()

from airunner_common.get_logger import get_logger
from airunner_common.settings import AIRUNNER_LOG_LEVEL
from airunner_native.crash_handler import install_crash_handlers
from airunner_common.logging_utils import (
    configure_noisy_loggers,
)

_HEADLESS_VALUES = {"1", "true", "yes", "on"}

logger = get_logger(__name__, level=AIRUNNER_LOG_LEVEL)


def _parse_launcher_args(
    argv: Optional[Sequence[str]] = None,
) -> tuple[bool, list[str]]:
    """Return whether headless mode is requested and sanitized args."""
    requested = os.environ.get("AIRUNNER_HEADLESS", "0")
    headless_requested = requested.strip().lower() in _HEADLESS_VALUES
    sanitized_args: list[str] = []
    for arg in (sys.argv[1:] if argv is None else argv):
        if arg == "--headless":
            headless_requested = True
            continue
        sanitized_args.append(arg)
    return headless_requested, sanitized_args


def _run_headless_launcher(
    argv: Optional[Sequence[str]] = None,
) -> int:
    """Delegate execution to the service-owned headless entry point."""
    from airunner_services.bin.airunner_headless import main as headless_main

    return headless_main(argv)


def _configure_test_mode():
    """Compatibility wrapper for service-owned test-mode setup."""
    from airunner_services.config.test_mode import configure_test_mode

    configure_test_mode()


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Dispatch to the headless launcher flow.

    The desktop client was removed: a non-headless launch is an
    explicit error, not a desktop bootstrap.
    """
    install_crash_handlers()
    configure_noisy_loggers()
    headless_requested, sanitized_args = _parse_launcher_args(argv)
    if not headless_requested:
        print(
            "The AIRunner desktop client was removed; only the headless "
            "service surface remains. Re-run with --headless (or set "
            "AIRUNNER_HEADLESS=1).",
            file=sys.stderr,
        )
        return 2
    if argv is not None:
        sys.argv = [sys.argv[0], *sanitized_args]
    return _run_headless_launcher(sanitized_args)


if __name__ == "__main__":
    raise SystemExit(main())
