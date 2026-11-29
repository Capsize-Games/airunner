"""Unit tests for ``airunner_native.launcher._parse_launcher_args``.

Issue #2504: the parser iterated ``argv or sys.argv[1:]``, so an explicit
empty argv list counted as "no argv given" and the parser silently fell
back to the host process command line, inheriting flags such as
``--headless`` that the caller never asked for.
"""

from __future__ import annotations

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
for _entry in (_PROJECT_ROOT / "native" / "src", _PROJECT_ROOT / "debian" / "vendor"):
    if str(_entry) not in sys.path:
        sys.path.insert(0, str(_entry))

from airunner_native.launcher import _parse_launcher_args  # noqa: E402


def test_empty_argv_does_not_inherit_sys_argv(monkeypatch):
    """An explicit empty list means "no arguments", not "read sys.argv"."""
    monkeypatch.delenv("AIRUNNER_HEADLESS", raising=False)
    monkeypatch.setattr(sys, "argv", ["prog", "--headless", "leftover-from-real-argv"])
    assert _parse_launcher_args([]) == (False, [])


def test_none_argv_falls_back_to_sys_argv(monkeypatch):
    """Omitting argv keeps the documented fallback to the real command line."""
    monkeypatch.delenv("AIRUNNER_HEADLESS", raising=False)
    monkeypatch.setattr(sys, "argv", ["prog", "--headless", "leftover-from-real-argv"])
    assert _parse_launcher_args(None) == (True, ["leftover-from-real-argv"])


def test_explicit_args_are_parsed(monkeypatch):
    monkeypatch.delenv("AIRUNNER_HEADLESS", raising=False)
    monkeypatch.setattr(sys, "argv", ["prog"])
    assert _parse_launcher_args(["--headless", "foo"]) == (True, ["foo"])
