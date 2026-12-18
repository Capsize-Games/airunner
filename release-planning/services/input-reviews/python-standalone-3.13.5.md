# Standalone CPython 3.13.5 Docker Runtime Input Review (issue #2449)

Review date: 2026-12-18. Replaces the mutable `ppa:deadsnakes/ppa` Ubuntu apt
origin (`python3.13` / `python3.13-dev`) in `Dockerfile` with a single
hash-locked standalone CPython 3.13.5 build.

## Reviewed input

- Project: [`astral-sh/python-build-standalone`](https://github.com/astral-sh/python-build-standalone)
- Release tag: `20250712` (`https://github.com/astral-sh/python-build-standalone/releases/tag/20250712`)
- Asset: `cpython-3.13.5+20250712-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz`
- Exact size: `35449370` bytes
- Exact SHA-256: `e42827755c227d3ea31b0c887230db1cd411e8bddf84f16341a989de2d352c51`
  (matches official release `SHA256SUMS` byte-for-byte)
- Checked-in lock: `packaging/linux/python-standalone-3.13.5-lock.json`
- Staging tool: `scripts/stage_docker_os_runtime.py --kind python-standalone`

## Contents, licenses, and install hooks

- **Install hooks:** None. Plain `.tar.gz` extracted offline (`RUN --network=none`)
  into `/opt/python-3.13.5` only after `sha256sum -c SHA256SUMS` succeeds.
- **Included binaries/headers:** `python/bin/python3.13`,
  `python/include/python3.13/Python.h`, `python/lib/libpython3.13.so*`,
  and standard library.
- **License:** PSF-2.0 (`python/lib/python3.13/LICENSE.txt`, copied into
  `/usr/share/doc/airunner/legal/python-standalone/LICENSE.txt` inside the
  image alongside `staging-receipt.json`, `SHA256SUMS`, and the lock file).
- **Security & provenance:** Fetched exclusively over HTTPS from pinned GitHub
  release hosts (`github.com`, `objects.githubusercontent.com`,
  `release-assets.githubusercontent.com`), verified by exact byte size and
  SHA-256 before extraction. No PPA GPG keys, no `software-properties-common`,
  and no mutable apt upgrades are introduced.
- **Runtime verification:** `Dockerfile` verifies `sys.version_info[:3] == (3, 13, 5)`
  offline immediately after extraction and creates the isolated
  `/opt/airunner-venv` via `python3.13 -m venv --without-pip`, then installs
  the reviewed hash-locked bootstrap/runtime/builder wheels offline.
