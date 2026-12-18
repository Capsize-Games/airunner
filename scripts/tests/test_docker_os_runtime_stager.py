"""Unit and contract tests for offline Docker OS and Python 3.13.5 staging."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlparse

import pytest

from scripts import stage_docker_os_runtime as stager


class _FakeResponse(io.BytesIO):
    """Minimal urlopen response double with final URL."""

    def __init__(self, data: bytes, url: str) -> None:
        super().__init__(data)
        self._url = url

    def geturl(self) -> str:
        return self._url

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


def _sample_os_lock(payload: bytes) -> dict:
    sha = hashlib.sha256(payload).hexdigest()
    return {
        "schema_version": 1,
        "kind": "docker-os-runtime",
        "package_count": 1,
        "packages": [
            {
                "Package": "curl",
                "Version": "8.5.0-2ubuntu10.17",
                "Architecture": "amd64",
                "Source": "curl",
                "Filename": (
                    "pool/main/c/curl/curl_8.5.0-2ubuntu10.17_amd64.deb"
                ),
                "Size": str(len(payload)),
                "SHA256": sha,
                "Depends": "",
                "Pre-Depends": "",
            }
        ],
    }


def _sample_py_lock(payload: bytes) -> dict:
    sha = hashlib.sha256(payload).hexdigest()
    url = (
        "https://github.com/astral-sh/python-build-standalone/"
        "releases/download/20250712/cpython-3.13.5.tar.gz"
    )
    return {
        "schema_version": 1,
        "kind": "python-standalone",
        "python_version": "3.13.5",
        "filename": "cpython-3.13.5.tar.gz",
        "url": url,
        "size_bytes": len(payload),
        "sha256": sha,
    }


def test_stage_os_runtime_uses_snapshot_fallback_on_404(
    tmp_path: Path,
) -> None:
    payload = b"fake-deb-bytes"
    lock_path = tmp_path / "os-lock.json"
    lock_path.write_text(
        json.dumps(_sample_os_lock(payload)), encoding="utf-8"
    )
    seen_urls: list[str] = []

    def fake_open(req, timeout=60):
        url = req.full_url
        seen_urls.append(url)
        if urlparse(url).hostname == "archive.ubuntu.com":
            raise HTTPError(url, 404, "Not Found", {}, None)
        return _FakeResponse(payload, url)

    out = tmp_path / "staged-os"
    receipt = stager.stage_os_runtime(
        out, opener=fake_open, lock_path=lock_path
    )
    assert receipt["package_count"] == 1
    assert any(
        urlparse(u).hostname == "snapshot.ubuntu.com" for u in seen_urls
    )
    deb_path = out / "debs/curl_8.5.0-2ubuntu10.17_amd64.deb"
    assert deb_path.read_bytes() == payload
    assert (out / "SHA256SUMS").is_file()


def test_stage_os_runtime_rejects_tampered_digest_and_bad_redirect(
    tmp_path: Path,
) -> None:
    payload = b"good-deb"
    lock_path = tmp_path / "os-lock.json"
    lock_path.write_text(
        json.dumps(_sample_os_lock(payload)), encoding="utf-8"
    )

    def bad_hash(req, timeout=60):
        return _FakeResponse(b"evil-deb", req.full_url)

    with pytest.raises(stager.StageError, match="size or SHA-256"):
        stager.stage_os_runtime(
            tmp_path / "bad-hash", opener=bad_hash, lock_path=lock_path
        )

    def bad_redirect(req, timeout=60):
        return _FakeResponse(payload, "https://evil.example.invalid/pkg.deb")

    with pytest.raises(stager.StageError, match="redirected outside"):
        stager.stage_os_runtime(
            tmp_path / "bad-host", opener=bad_redirect, lock_path=lock_path
        )


def test_stage_python_standalone_verifies_hash_and_cache(
    tmp_path: Path,
) -> None:
    payload = b"fake-cpython-tarball"
    lock_path = tmp_path / "py-lock.json"
    lock_path.write_text(
        json.dumps(_sample_py_lock(payload)), encoding="utf-8"
    )
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "cpython-3.13.5.tar.gz").write_bytes(payload)

    def no_network(*_args, **_kwargs):
        pytest.fail("cached verified archive must not fetch over network")

    out = tmp_path / "staged-py"
    receipt = stager.stage_python_standalone(
        out, cache_dir=cache, opener=no_network, lock_path=lock_path
    )
    assert receipt["python_version"] == "3.13.5"
    assert receipt["source"] == "verified_cache"
    assert (out / "cpython-3.13.5.tar.gz").read_bytes() == payload


def test_checked_in_docker_os_and_python_locks_and_workflow_contract() -> None:
    os_lock = json.loads(stager.OS_LOCK_PATH.read_text(encoding="utf-8"))
    py_lock = json.loads(stager.PY_LOCK_PATH.read_text(encoding="utf-8"))
    assert os_lock["package_count"] == 15
    assert py_lock["python_version"] == "3.13.5"

    workflow = (
        stager.ROOT / ".github/workflows/docker-release.yml"
    ).read_text(encoding="utf-8")
    dockerfile = (stager.ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "stage_docker_os_runtime.py" in workflow
    assert "--kind os-runtime" in workflow
    assert "--kind python-standalone" in workflow
    assert "fetch_vendor_binaries.py" in workflow
    assert "ppa:deadsnakes/ppa" not in dockerfile
    assert "add-apt-repository" not in dockerfile
    assert "software-properties-common" not in dockerfile
    os_receipt = 'os-runtime/staging-receipt.json"), "docker-os-runtime", 15'
    assert os_receipt in dockerfile
