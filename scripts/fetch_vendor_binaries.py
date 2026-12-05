"""Fetch release-input binaries from the immutable vendor release.

Forward-only tracked-binary migration (issue #2479): large release inputs
live in the ``vendor-binaries-v1`` GitHub release instead of git. This
helper restores them to their in-tree paths with SHA-256 verification,
so staging scripts and probes keep working on a fresh clone.

Only the standard library is used. Existing files with matching digests
are never re-downloaded. Any digest mismatch aborts before install.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import urllib.request
from pathlib import Path

VENDOR_TAG = "vendor-binaries-v1"
VENDOR_RELEASE = (
    "https://github.com/Capsize-Games/airunner/releases/download/"
    f"{VENDOR_TAG}"
)

# repo_path -> sha256. Mirrors vendor-manifest.json in the release.
# Regenerate with: sha256sum over the vendor release asset set.
_WHEELHOUSE = "package/wheelhouse/"
_INPUT_SOURCES = (
    "package/source-bundles/libzim-3.7.0-native-9.3.0/"
    "input-sources/"
)


VENDOR_FILES: dict[str, str] = {
    _INPUT_SOURCES + "icu4c-79.1-sources.tgz":
        "06fa63ecb521048f8082f12ad988f6b678d90cbd88aafce24cbc94902b191d99",
    _INPUT_SOURCES + "libzim-9.3.0.tar.gz":
        "ee377024a5e8956fe3aeff5849998dde619d8da2e25e7c2965b2018c498fb0a4",
    _INPUT_SOURCES + "python-libzim-3.7.0-capsize.tar.gz":
        "5a2703d7a740d6626a95c841a8e5b3339a2bfb36307ea83a391ff3d03fa3c5d9",
    _INPUT_SOURCES + "util-linux_2.41.5-0+deb13u1.debian.tar.xz":
        "5b327ccd22f0f4ed28a389870aa51d04ecedb8693e52a1d122850f2b3188cbf6",
    _INPUT_SOURCES + "util-linux_2.41.5-0+deb13u1.dsc":
        "43e9b2cbebd10fdc598c4ad10217c8202c28de53af6eafc892c8e9b5cbf3a3a5",
    _INPUT_SOURCES + "util-linux_2.41.5.orig.tar.xz":
        "f586e35d320ff537aab3ffeca37e9ecd482ccbe013590db4429a414d8aa6a728",
    _INPUT_SOURCES + "xapian-core-1.4.32.tar.xz":
        "c4fd64e81127311756adf5579268d14a79f285ce8ac4ead0930c96195897aece",
    _INPUT_SOURCES + "xz-5.2.11.tar.xz":
        "503b4a9fb405e70e1d3912e418fdffe5de27e713e58925fb67e12d20d03a77bc",
    _INPUT_SOURCES + "zlib_1.3.dfsg+really1.3.1-1.debian.tar.xz":
        "9ed525955ce9fb0c1b39be8ff98f73450dbfc6305a9a27e6149c8972d38a0a9e",
    _INPUT_SOURCES + "zlib_1.3.dfsg+really1.3.1-1.dsc":
        "ede2791e29c1d3b422f9208bdd7edf040c20445ea1e7453a72037576e64fa197",
    _INPUT_SOURCES + "zlib_1.3.dfsg+really1.3.1.orig.tar.gz":
        "60dd315c07f616887caa029408308a018ace66e3d142726a97db164b3b8f69fb",
    _INPUT_SOURCES + "zstd-1.5.4.tar.gz":
        "0f470992aedad543126d06efab344dc5f3e171893810455787d38347343a4424",
    _WHEELHOUSE + "docopt-0.6.2-py2.py3-none-any.whl":
        "8423591f153f451e5ef653763edd922b9298e06071e0bcdfbc42bec8181a0d06",
    _WHEELHOUSE + "psycopg-3.3.7-py3-none-any.whl":
        "d592e88a077e01ff57f22d59f16e828b92f2b2d9f439b6679d582b48d74cf306",
}


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    request = urllib.request.Request(
        url, headers={"Accept": "application/octet-stream"}
    )
    with urllib.request.urlopen(request, timeout=300) as response:
        with open(tmp, "wb") as handle:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                handle.write(chunk)
    os.replace(tmp, dest)


def fetch_missing(root: Path | None = None) -> list[str]:
    """Download absent vendor binaries, verifying every digest."""
    root = root or _repo_root()
    restored: list[str] = []
    for rel_path, expected in VENDOR_FILES.items():
        dest = root / rel_path
        if dest.is_file() and _sha256(dest) == expected:
            continue
        if dest.is_file():
            raise ValueError(
                f"digest mismatch for existing {rel_path}; "
                "refusing to overwrite"
            )
        asset = rel_path.rsplit("/", 1)[-1]
        _download(f"{VENDOR_RELEASE}/{asset}", dest)
        actual = _sha256(dest)
        if actual != expected:
            dest.unlink(missing_ok=True)
            raise ValueError(f"digest mismatch for fetched {rel_path}")
        restored.append(rel_path)
    return restored


def main(argv: list[str]) -> int:
    restored = fetch_missing()
    for rel_path in restored:
        print(f"restored {rel_path}")
    if not restored:
        print("all vendor binaries present and verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
