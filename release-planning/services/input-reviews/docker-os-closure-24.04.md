# Docker OS package closure review (Ubuntu 24.04, issue #2449)

Review updated: 2026-12-18. All mutable `apt-get` installs and the external
`ppa:deadsnakes/ppa` origin have been removed from `Dockerfile` and replaced
with hash-locked, offline (`--network=none`, `--no-download`) closures staged
before the image build and verified by `dpkg-query` after installation.

## Pinned closures in `Dockerfile`

1. **Base image:** `nvidia/cuda:12.9.2-devel-ubuntu24.04` pinned by digest
   `sha256:16656a1ef115bca9e1f820c6349876f1486d2b3c9a0e615773799fe402960dc5`.
   Already provides `build-essential` (`12.10ubuntu1`), `gcc`/`g++`
   (`4:13.2.0-7ubuntu1`), `ca-certificates` (`20240203`), and CUDA 12.9.2 dev
   headers/tools needed for runtime Triton JIT compilation.
2. **PostgreSQL Noble runtime + glibc build-supplement closures (24 + 2 pkgs):**
   `packaging/linux/postgresql-libpq-noble-runtime-lock.json` and
   `packaging/linux/postgresql-libpq-noble-build-supplement-lock.json`, staged
   by `scripts/stage_postgresql_runtime.py` (with canonical Ubuntu immutable
   snapshot fallback `https://snapshot.ubuntu.com/ubuntu/20261103T180000Z/`
   for archive-rotated security updates).
3. **Minimal headless Docker OS runtime closure (15 pkgs):**
   `packaging/linux/docker-os-noble-runtime-lock.json`, staged by
   `scripts/stage_docker_os_runtime.py --kind os-runtime` from Ubuntu 24.04
   Noble `pool/main/` (immutable snapshot fallback
   `https://snapshot.ubuntu.com/ubuntu/20261218T060000Z/`).
4. **Standalone CPython 3.13.5 runtime (1 archive):**
   `packaging/linux/python-standalone-3.13.5-lock.json`, reviewed in
   `release-planning/services/input-reviews/python-standalone-3.13.5.md`,
   staged by `scripts/stage_docker_os_runtime.py --kind python-standalone`.
5. **Python wheel closures (bootstrap, runtime, builder):**
   Staged from hash-pinned manifests with `--require-hashes --no-index`.
6. **Native sidecars & speech:**
   `airunner-native v0.3.0` CPU + `cuda-sm120a` profile and offline-built
   reviewed `espeak-ng 1.52.0`.

## Removed historical apt inputs (retention/removal rationale)

- `software-properties-common`, `ppa:deadsnakes/ppa`, `python3.13`,
  `python3.13-dev`: **removed** — replaced by hash-locked standalone CPython
  `3.13.5+20250712` (zero PPA GPG keys, zero apt maintainer scripts).
- `pulseaudio`, `portaudio19-dev`, `libasound2-dev`: **removed** — belonged to
  retired desktop local-speaker/microphone playback; headless HTTP/WS voice
  routes stream WAV bytes via reviewed `espeak-ng` and `whisper-server`.
- `ffmpeg`: **removed** — pulled 216 Ubuntu `universe`/X11/Wayland/Mesa
  packages and was only referenced by the retired video pipeline.
- `wget`, `git`, `cmake`, `pkg-config`, `libprotobuf-dev`,
  `protobuf-compiler`: **removed** — zero build-from-source steps execute
  inside the runtime image (all 244 wheels are prebuilt and installed offline;
  `espeak-ng` builds in its own isolated offline build container with pinned
  CMake `3.31.6`).
- `build-essential`: **already in base image** (`12.10ubuntu1`) and retained
  with the glibc compatibility supplement for Triton CUDA kernel compilation.

## Retained 15-package Ubuntu Noble `main` OS closure

Signed Ubuntu Archive Master Key fingerprint:
`F6ECB3762474EDA9D21B7022871920D1991BC93C`.

Authenticated index digests recorded on 2026-12-18:
- `noble-main-amd64-Packages.gz`: `1808488` bytes, SHA-256 `e0d7e4cbb09d2aa7f9e104a1488817417bc9d85f3e5d9a21156a52ec641ae531`
- `noble-security-main-amd64-Packages.gz`: `1620822` bytes, SHA-256 `4b101684a4cd41d27f0e8f4c53ded34791feafea6107d2246f226e23224c76c3`
- `noble-updates-main-amd64-Packages.gz`: `1921550` bytes, SHA-256 `40227448c0f63198635d0fd69678b18ecce4922119bb1183e0d02f61c743ad0f`

**Maintainer install hooks inspection:** Inspected all 15 `.deb` control
archives (`dpkg-deb --ctrl-tarfile`); **0 of 15** carry `preinst`, `postinst`,
`prerm`, or `postrm` shell scripts (pure library/binary extraction + standard
`ldconfig` triggers).

| Package | Version | Size (B) | Source | License summary | Rationale |
|---|---|---|---|---|---|
| `curl` | `8.5.0-2ubuntu10.17` | 226490 | `curl` | curl/MIT, BSD-3, ISC | Container `HEALTHCHECK` (`curl -f http://localhost:8080/health`) |
| `libcurl4t64` | `8.5.0-2ubuntu10.17` | 344790 | `curl` | curl/MIT, BSD-3, ISC | Direct dep of `curl` |
| `libbrotli1` | `1.1.0-2ubuntu0.1` | 330968 | `brotli` | MIT | Direct dep of `libcurl4t64` |
| `libnghttp2-14` | `1.59.0-1ubuntu0.5` | 74682 | `nghttp2` | MIT / Expat | Direct dep of `libcurl4t64` |
| `libpsl5t64` | `0.21.2-1.1build1` | 57072 | `libpsl` | MIT | Direct dep of `libcurl4t64` |
| `librtmp1` | `2.4+20151223.gitfa8646d.1-2build7` | 56342 | `rtmpdump` | LGPL-2.1+ (lib) / GPL-2+ | Direct dep of `libcurl4t64` |
| `libssh-4` | `0.10.6-2ubuntu0.6` | 191214 | `libssh` | LGPL-2.1 / BSD-3 | Direct dep of `libcurl4t64` |
| `libsndfile1` | `1.2.2-1ubuntu5.24.04.3` | 209566 | `libsndfile` | LGPL-2.1+ / BSD | System audio runtime lib for audio I/O |
| `libflac12t64` | `1.4.3+ds-2.1ubuntu2` | 197320 | `flac` | BSD-3 / LGPL-2.1+ | Direct dep of `libsndfile1` |
| `libmp3lame0` | `3.100-6build1` | 142342 | `lame` | LGPL-2.1+ / BSD-3 | Direct dep of `libsndfile1` |
| `libmpg123-0t64` | `1.32.5-1ubuntu1.1` | 169494 | `mpg123` | LGPL-2.1 | Direct dep of `libsndfile1` |
| `libogg0` | `1.3.5-3build1` | 22686 | `libogg` | BSD-3 | Direct dep of `libsndfile1` |
| `libopus0` | `1.4-1build1` | 208122 | `opus` | BSD-3 / BSD-2 | Direct dep of `libsndfile1` |
| `libvorbis0a` | `1.3.7-1build3` | 97554 | `libvorbis` | BSD-3 | Direct dep of `libsndfile1` |
| `libvorbisenc2` | `1.3.7-1build3` | 80818 | `libvorbis` | BSD-3 | Direct dep of `libsndfile1` |

All shared security libraries (`libc6=2.39-0ubuntu8.9`, `libssl3t64`,
`libgssapi-krb5-2=1.20.1-6ubuntu2.10`, `libldap2`, `libgnutls30t64`) are
satisfied by the separate reviewed PostgreSQL Noble runtime closure with zero
version drift, verified post-install across all 41 packages by `dpkg-query`.
