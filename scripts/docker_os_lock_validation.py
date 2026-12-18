"""Validation and checked-IO helpers for locked Docker OS/Python inputs."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path, PurePosixPath
from typing import BinaryIO
from urllib.parse import urlparse


UBUNTU_HOSTS = frozenset({"archive.ubuntu.com", "snapshot.ubuntu.com"})
GITHUB_HOSTS = frozenset(
    {
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
    }
)
MAX_LOCK_BYTES = 1024 * 1024
MAX_ARCHIVE_BYTES = 128 * 1024 * 1024
CHUNK_BYTES = 1024 * 1024


class StageError(RuntimeError):
    """A locked Docker OS or Python input failed validation or staging."""


def sha256_file(path: Path) -> str:
    """Return the lowercase SHA-256 digest of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(CHUNK_BYTES):
            digest.update(block)
    return digest.hexdigest()


def safe_deb_path(value: object) -> PurePosixPath:
    """Validate an Ubuntu main pool relative archive path."""
    if not isinstance(value, str):
        raise StageError("package Filename must be text")
    path = PurePosixPath(value)
    if (
        not value.startswith("pool/main/")
        or path.is_absolute()
        or "\\" in value
        or any(part in {"", ".", ".."} for part in path.parts)
    ):
        raise StageError(f"unsafe package path: {value!r}")
    return path


def read_lock_file(path: Path) -> tuple[dict, bytes, str]:
    """Read, bound-check, and parse one JSON lock file."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise StageError(f"cannot read lock {path.name}: {exc}") from exc
    if len(raw) > MAX_LOCK_BYTES:
        raise StageError(f"lock exceeds size limit: {path.name}")
    try:
        data = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise StageError(f"invalid lock JSON {path.name}: {exc}") from exc
    if not isinstance(data, dict):
        raise StageError("lock payload must be a JSON object")
    return data, raw, hashlib.sha256(raw).hexdigest()


def _validate_os_pkg(pkg: object, seen: set[str]) -> None:
    if not isinstance(pkg, dict):
        raise StageError("invalid package entry")
    name, ver = pkg.get("Package"), pkg.get("Version")
    if not isinstance(name, str) or not re.fullmatch(
        r"[a-z0-9][a-z0-9+.-]*", name
    ):
        raise StageError(f"invalid package name: {name!r}")
    if name in seen:
        raise StageError(f"duplicate package: {name}")
    seen.add(name)
    if not isinstance(ver, str) or not re.fullmatch(
        r"[A-Za-z0-9.+:~_-]+", ver
    ):
        raise StageError(f"invalid version for {name}")
    if pkg.get("Architecture") != "amd64":
        raise StageError(f"unsupported arch for {name}")
    safe_deb_path(pkg.get("Filename"))
    size = int(pkg.get("Size", "0"))
    if not 0 < size <= MAX_ARCHIVE_BYTES:
        raise StageError(f"invalid size for {name}")
    if not re.fullmatch(r"[0-9a-f]{64}", str(pkg.get("SHA256", ""))):
        raise StageError(f"invalid SHA-256 for {name}")


def validate_os_lock(lock: dict) -> list[dict]:
    """Validate the Ubuntu Noble Docker OS runtime lock object."""
    if lock.get("kind") != "docker-os-runtime":
        raise StageError("unexpected OS runtime lock kind")
    pkgs = lock.get("packages")
    if not isinstance(pkgs, list) or len(pkgs) != lock.get("package_count"):
        raise StageError("package count mismatch in OS runtime lock")
    seen: set[str] = set()
    for pkg in pkgs:
        _validate_os_pkg(pkg, seen)
    return pkgs


def validate_py_lock(lock: dict) -> dict:
    """Validate the standalone CPython 3.13.5 lock object."""
    if lock.get("kind") != "python-standalone":
        raise StageError("unexpected python-standalone lock kind")
    if not re.fullmatch(r"[0-9a-f]{64}", str(lock.get("sha256", ""))):
        raise StageError("invalid python-standalone SHA-256")
    size = lock.get("size_bytes")
    if not isinstance(size, int) or not 0 < size <= MAX_ARCHIVE_BYTES:
        raise StageError("invalid python-standalone size_bytes")
    parsed = urlparse(str(lock.get("url", "")))
    if parsed.scheme != "https" or parsed.hostname not in GITHUB_HOSTS:
        raise StageError("python-standalone URL must use pinned GitHub host")
    return lock


def stream_checked(
    source: BinaryIO, dest: Path, expected_size: int, expected_sha: str
) -> None:
    """Stream bytes to dest while enforcing exact size and SHA-256."""
    digest = hashlib.sha256()
    total = 0
    try:
        with dest.open("xb") as out:
            while block := source.read(CHUNK_BYTES):
                total += len(block)
                if total > expected_size:
                    raise StageError("download exceeded locked size")
                digest.update(block)
                out.write(block)
            out.flush()
            os.fsync(out.fileno())
    except Exception:
        dest.unlink(missing_ok=True)
        raise
    if total != expected_size or digest.hexdigest() != expected_sha:
        dest.unlink(missing_ok=True)
        raise StageError("archive size or SHA-256 differs from lock")


def open_cached_regular(path: Path) -> BinaryIO:
    """Open a cached artifact safely without following symlinks."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise StageError(f"cached file is not regular: {path.name}")
    return os.fdopen(fd, "rb")
