#!/usr/bin/env python3
"""Stage hash-locked Ubuntu 24.04 OS and standalone Python 3.13.5 inputs."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

try:
    from scripts import docker_os_lock_validation as v
except ImportError:
    import docker_os_lock_validation as v

ROOT = Path(__file__).resolve().parents[1]
OS_LOCK_PATH = ROOT / "packaging/linux/docker-os-noble-runtime-lock.json"
PY_LOCK_PATH = ROOT / "packaging/linux/python-standalone-3.13.5-lock.json"
ARCHIVE_BASE = "https://archive.ubuntu.com/ubuntu/"
SNAPSHOT_BASE = "https://snapshot.ubuntu.com/ubuntu/20261218T060000Z/"
TIMEOUT_SECONDS = 60
StageError = v.StageError


def _download_one(
    url: str,
    allowed_hosts: frozenset[str],
    dest: Path,
    size: int,
    sha256: str,
    opener: Callable,
) -> str:
    temp = dest.with_name(f".{dest.name}.partial")
    req = Request(url, headers={"User-Agent": "airunner-docker-stager/1"})
    try:
        with opener(req, timeout=TIMEOUT_SECONDS) as resp:
            final = urlparse(resp.geturl())
            if final.scheme != "https" or final.hostname not in allowed_hosts:
                raise StageError(f"redirected outside hosts: {final.hostname}")
            v.stream_checked(resp, temp, size, sha256)
            os.replace(temp, dest)
        return url
    except Exception:
        temp.unlink(missing_ok=True)
        raise


def _download_checked(
    urls: tuple[str, ...],
    allowed_hosts: frozenset[str],
    dest: Path,
    size: int,
    sha256: str,
    opener: Callable,
) -> str:
    for idx, url in enumerate(urls):
        try:
            return _download_one(
                url, allowed_hosts, dest, size, sha256, opener
            )
        except HTTPError as exc:
            if exc.code == 404 and idx + 1 < len(urls):
                continue
            raise StageError(f"HTTP fetch failed {dest.name}: {exc}") from exc
        except (OSError, URLError, TimeoutError) as exc:
            raise StageError(f"fetch failed {dest.name}: {exc}") from exc
    raise StageError(f"all sources exhausted for {dest.name}")


def _stage_artifact(
    filename: str,
    urls: tuple[str, ...],
    allowed_hosts: frozenset[str],
    dest_dir: Path,
    size: int,
    sha256: str,
    cache_dir: Path | None,
    opener: Callable,
) -> tuple[str, str | None]:
    dest = dest_dir / filename
    cached = cache_dir / filename if cache_dir else None
    if cached is not None and (cached.exists() or cached.is_symlink()):
        if cached.is_symlink():
            raise StageError(f"refusing symlink in cache: {filename}")
        temp = dest.with_name(f".{filename}.partial")
        with v.open_cached_regular(cached) as handle:
            v.stream_checked(handle, temp, size, sha256)
            os.replace(temp, dest)
        return "verified_cache", None
    url = _download_checked(urls, allowed_hosts, dest, size, sha256, opener)
    return "canonical_download", url


def _validate_output(output: Path) -> Path:
    if not output.is_absolute() or output.is_symlink():
        raise StageError("--output-dir must be an absolute non-symlink path")
    target = output.parent.resolve(strict=True) / output.name
    if target == ROOT or ROOT in target.parents:
        raise StageError("--output-dir must be outside the repository")
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise StageError("--output-dir must not exist or must be empty")
    return target


def _finalize_stage(temp: Path, target: Path, receipt: dict) -> dict:
    (temp / "staging-receipt.json").write_text(
        json.dumps(receipt, indent=2, sort_keys=True) + "\n", "utf-8"
    )
    sums = [
        f"{v.sha256_file(p)}  {p.relative_to(temp).as_posix()}"
        for p in sorted(temp.rglob("*"))
        if p.is_file() and p.name != "SHA256SUMS"
    ]
    (temp / "SHA256SUMS").write_text("\n".join(sums) + "\n", "ascii")
    for path in temp.rglob("*"):
        path.chmod(0o755 if path.is_dir() else 0o644)
    temp.chmod(0o755)
    if target.exists():
        target.rmdir()
    os.replace(temp, target)
    return receipt


def _stage_os_pkg(
    pkg: dict, deb_dir: Path, cache_dir: Path | None, opener: Callable
) -> dict:
    rel = pkg["Filename"]
    fname = v.safe_deb_path(rel).name
    src, url = _stage_artifact(
        fname,
        (ARCHIVE_BASE + rel, SNAPSHOT_BASE + rel),
        v.UBUNTU_HOSTS,
        deb_dir,
        int(pkg["Size"]),
        pkg["SHA256"],
        cache_dir,
        opener,
    )
    return {
        "package": pkg["Package"],
        "version": pkg["Version"],
        "filename": fname,
        "size_bytes": int(pkg["Size"]),
        "sha256": pkg["SHA256"],
        "source": src,
        "source_url": url,
    }


def stage_os_runtime(
    output: Path,
    cache_dir: Path | None = None,
    opener: Callable = urlopen,
    lock_path: Path = OS_LOCK_PATH,
) -> dict:
    """Stage the hash-locked Ubuntu 24.04 OS runtime .deb closure."""
    lock, lock_bytes, lock_sha = v.read_lock_file(lock_path)
    pkgs = v.validate_os_lock(lock)
    target = _validate_output(output)
    temp = Path(tempfile.mkdtemp(prefix=f".{target.name}.", dir=target.parent))
    try:
        deb_dir = temp / "debs"
        deb_dir.mkdir()
        staged = [_stage_os_pkg(p, deb_dir, cache_dir, opener) for p in pkgs]
        install_txt = "\n".join(f"{p['Package']}={p['Version']}" for p in pkgs)
        (temp / "install-packages.txt").write_text(install_txt + "\n", "ascii")
        (temp / "docker-os-noble-runtime-lock.json").write_bytes(lock_bytes)
        receipt = {
            "schema_version": 1,
            "kind": "docker-os-runtime",
            "package_count": len(staged),
            "lock_sha256": lock_sha,
            "packages": staged,
        }
        return _finalize_stage(temp, target, receipt)
    except Exception:
        shutil.rmtree(temp, ignore_errors=True)
        raise


def stage_python_standalone(
    output: Path,
    cache_dir: Path | None = None,
    opener: Callable = urlopen,
    lock_path: Path = PY_LOCK_PATH,
) -> dict:
    """Stage the hash-locked standalone CPython 3.13.5 archive."""
    lock, lock_bytes, lock_sha = v.read_lock_file(lock_path)
    v.validate_py_lock(lock)
    target = _validate_output(output)
    temp = Path(tempfile.mkdtemp(prefix=f".{target.name}.", dir=target.parent))
    try:
        src, url = _stage_artifact(
            lock["filename"],
            (lock["url"],),
            v.GITHUB_HOSTS,
            temp,
            lock["size_bytes"],
            lock["sha256"],
            cache_dir,
            opener,
        )
        (temp / "python-standalone-3.13.5-lock.json").write_bytes(lock_bytes)
        receipt = {
            "schema_version": 1,
            "kind": "python-standalone",
            "python_version": lock["python_version"],
            "filename": lock["filename"],
            "size_bytes": lock["size_bytes"],
            "sha256": lock["sha256"],
            "lock_sha256": lock_sha,
            "source": src,
            "source_url": url,
        }
        return _finalize_stage(temp, target, receipt)
    except Exception:
        shutil.rmtree(temp, ignore_errors=True)
        raise


def main() -> int:
    """CLI entrypoint for offline Docker OS and Python input staging."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument(
        "--kind", choices=("os-runtime", "python-standalone"), required=True
    )
    parser.add_argument("--cache-dir", type=Path)
    args = parser.parse_args()
    try:
        fn = (
            stage_os_runtime
            if args.kind == "os-runtime"
            else stage_python_standalone
        )
        receipt = fn(args.output_dir, args.cache_dir)
    except (OSError, StageError) as exc:
        parser.exit(2, f"error: {exc}\n")
    print(json.dumps(receipt, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
