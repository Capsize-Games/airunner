"""Unit tests for stale model-download temp cleanup (issue #2475).

Covers fresh trees (kept), stale trees (removed), nested mtimes,
files vanishing mid-scan (gone, not an exception), and rmtree
permission failures staying loud (logged, reported False).
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import time
from unittest import mock

import pytest

from airunner_services.download_temp_cleanup import (
    cleanup_stale_download_dir,
    cleanup_stale_download_dirs,
)


def _backdate(tree: Path, age_seconds: float) -> None:
    """Pretend nothing under tree changed for age_seconds."""
    stamp = time.time() - age_seconds
    dirs = [tree]
    for root, dirnames, filenames in os.walk(tree):
        root_path = Path(root)
        dirs.extend(root_path / n for n in dirnames)
        for name in filenames:
            os.utime(root_path / name, (stamp, stamp))
    for entry in dirs:
        os.utime(entry, (stamp, stamp))


def test_fresh_dir_is_kept(tmp_path: Path) -> None:
    """A recently-written tree is kept."""
    target = tmp_path / ".downloading"
    target.mkdir()
    (target / "part.bin").write_bytes(b"partial")
    assert cleanup_stale_download_dir(target, max_age_seconds=3600) is False
    assert target.exists()


def test_stale_dir_is_removed(tmp_path: Path) -> None:
    """A fully stale tree is removed."""
    target = tmp_path / ".downloading"
    target.mkdir()
    (target / "part.bin").write_bytes(b"partial")
    _backdate(target, age_seconds=7200)
    assert cleanup_stale_download_dir(target, max_age_seconds=3600) is True
    assert not target.exists()


def test_nested_fresh_file_keeps_tree(tmp_path: Path) -> None:
    """A fresh nested file keeps an otherwise stale tree."""
    target = tmp_path / ".downloading"
    nested = target / "chunks"
    nested.mkdir(parents=True)
    (nested / "old.bin").write_bytes(b"old")
    _backdate(target, age_seconds=7200)
    (nested / "new.bin").write_bytes(b"new")
    assert cleanup_stale_download_dir(target, max_age_seconds=3600) is False
    assert target.exists()


def test_fully_stale_nested_tree_is_removed(tmp_path: Path) -> None:
    """Stale mtimes at every depth still count as stale."""
    target = tmp_path / ".downloading"
    nested = target / "chunks"
    nested.mkdir(parents=True)
    (nested / "old.bin").write_bytes(b"old")
    _backdate(target, age_seconds=7200)
    assert cleanup_stale_download_dir(target, max_age_seconds=3600) is True
    assert not target.exists()


def test_missing_and_non_dir_paths_return_false(tmp_path: Path) -> None:
    """Missing paths and plain files are kept, never raised on."""
    missing = tmp_path / ".downloading"
    assert cleanup_stale_download_dir(missing) is False
    plain = tmp_path / "model.bin"
    plain.write_bytes(b"model")
    assert cleanup_stale_download_dir(plain) is False


def test_deleted_mid_walk_returns_false(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tree deleted mid-scan is gone, not an exception."""
    real_walk = os.walk

    def _racing_walk(top, *args, **kwargs):
        shutil.rmtree(target, ignore_errors=True)
        yield from real_walk(top, *args, **kwargs)

    target = tmp_path / ".downloading"
    target.mkdir()
    (target / "part.bin").write_bytes(b"partial")
    monkeypatch.setattr(os, "walk", _racing_walk)
    assert cleanup_stale_download_dir(target, max_age_seconds=0) is False


def test_vanished_entry_does_not_abort_stale_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One file vanishing mid-scan does not abort stale cleanup."""
    real_stat = Path.stat

    def _flaky_stat(self, *args, **kwargs):
        if self.name == "b.bin":
            raise FileNotFoundError(f"gone: {self}")
        return real_stat(self, *args, **kwargs)

    target = tmp_path / ".downloading"
    target.mkdir()
    (target / "a.bin").write_bytes(b"a")
    (target / "b.bin").write_bytes(b"b")
    _backdate(target, age_seconds=7200)
    monkeypatch.setattr(Path, "stat", _flaky_stat)
    assert cleanup_stale_download_dir(target, max_age_seconds=3600) is True
    assert not target.exists()


def test_rmtree_permission_failure_is_not_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """rmtree permission errors stay loud: logged, reported False."""

    def _denied(path: object, *args: object, **kwargs: object) -> None:
        raise PermissionError(f"denied: {path}")

    target = tmp_path / ".downloading"
    target.mkdir()
    (target / "part.bin").write_bytes(b"partial")
    _backdate(target, age_seconds=7200)
    monkeypatch.setattr(shutil, "rmtree", _denied)
    logger = mock.Mock()
    result = cleanup_stale_download_dir(
        target, max_age_seconds=3600, logger=logger
    )
    assert result is False
    assert target.exists()
    logger.warning.assert_called_once()


def test_cleanup_dirs_removes_only_stale(tmp_path: Path) -> None:
    """The root sweep removes stale trees and keeps fresh ones."""
    stale = tmp_path / "a" / ".downloading"
    fresh = tmp_path / "b" / ".downloading"
    stale.mkdir(parents=True)
    fresh.mkdir(parents=True)
    (stale / "p.bin").write_bytes(b"p")
    (fresh / "p.bin").write_bytes(b"p")
    _backdate(stale, age_seconds=7200)
    removed = cleanup_stale_download_dirs(tmp_path, max_age_seconds=3600)
    assert removed == [stale]
    assert not stale.exists()
    assert fresh.exists()
