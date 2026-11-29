"""Regression tests: only one daemon may own the configured port.

The TCP-probe lock must refuse a second daemon while a listener holds the
port, and must become acquirable again once the listener goes away (no
stale on-disk state may block restarts).
"""

from __future__ import annotations

import socket
from types import SimpleNamespace

import pytest

from airunner_services.daemon import AIRunnerDaemon


def _daemon_on_port(port: int) -> AIRunnerDaemon:
    """Return a daemon instance bound to a config without side effects."""
    daemon = AIRunnerDaemon.__new__(AIRunnerDaemon)
    daemon.config = SimpleNamespace(
        config={"server": {"host": "127.0.0.1", "port": port}}
    )
    return daemon


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_free_port_is_acquirable() -> None:
    """Baseline: with nothing listening, the lock is acquired."""
    assert _daemon_on_port(_free_port())._acquire_lock() is True


def test_second_daemon_refused_while_port_listening() -> None:
    """A bound listener means another daemon is up: refuse to start."""
    port = _free_port()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.setsockopt(
            socket.SOL_SOCKET, socket.SO_REUSEADDR, 1
        )
        listener.bind(("127.0.0.1", port))
        listener.listen(1)
        assert _daemon_on_port(port)._acquire_lock() is False


def test_non_daemon_listener_also_blocks_start() -> None:
    """Any process squatting on the port blocks daemon start (fail closed).

    The probe cannot tell a real daemon from a stale listener, so it must
    refuse in both cases rather than risk two writers on one port.
    """
    port = _free_port()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as squatter:
        squatter.bind(("127.0.0.1", port))
        squatter.listen(1)
        assert _daemon_on_port(port)._acquire_lock() is False


def test_lock_reacquirable_after_listener_goes_away() -> None:
    """No stale state may survive: a closed listener frees the lock."""
    port = _free_port()
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", port))
    listener.listen(1)
    try:
        assert _daemon_on_port(port)._acquire_lock() is False
    finally:
        listener.close()

    assert _daemon_on_port(port)._acquire_lock() is True
