"""Target tests for the services coverage helper (issue #2410).

The helper retargeted the removed ``src/airunner`` GUI tree to the
services suite; these tests lock the default target and the component
selection contract.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest


_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_SCRIPTS_DIR = _PROJECT_ROOT / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from scripts import coverage_report  # noqa: E402


def test_default_target_is_services_tests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The default coverage run scans the services suite, not a GUI tree."""
    monkeypatch.chdir(_PROJECT_ROOT)
    assert coverage_report._pytest_args(None) == ["services/tests"]


def test_component_target_selects_services_subdirectory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A component selects its subdirectory of the services suite."""
    monkeypatch.chdir(_PROJECT_ROOT)
    assert coverage_report._pytest_args("fixtures") == [
        "services/tests/fixtures"
    ]


def test_unknown_component_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unconfigured component fails instead of scanning the wrong tree."""
    monkeypatch.chdir(_PROJECT_ROOT)
    with pytest.raises(SystemExit):
        coverage_report._pytest_args("no-such-component")


def test_failing_coverage_command_stops_the_run() -> None:
    """A failing coverage step aborts instead of writing a partial report."""
    with pytest.raises(SystemExit):
        coverage_report._run_command(["false"], None)
