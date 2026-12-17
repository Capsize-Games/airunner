# Docker OS package closure review (Ubuntu 24.04, issue #2449)

Review date: 2026-11-29. No image was built and no package was installed or
executed during this review; this is a source inventory of the mutable apt
inputs in `Dockerfile`, bounding what a future rebuild may resolve outside
the recorded release input set.

## Pinned (not mutable)

- Base image `nvidia/cuda:12.9.2-devel-ubuntu24.04` pinned by digest
  `sha256:16656a1ef115bca9e1f820c6349876f1486d2b3c9a0e615773799fe402960dc5`.
- PostgreSQL Noble runtime + build-supplement closures: staged from
  hash-verified local `.deb` inputs and version-checked after install
  (`staging-receipt.json`, 24 + 2 packages).
- Python wheel closures (bootstrap, runtime, builder): staged from
  hash-pinned manifests with `--require-hashes`, `--no-index` installs.

## Mutable apt inputs (unpinned, archive-current at build time)

Always installed:

- `software-properties-common`, `curl`, `wget`, `git`, `build-essential`,
  `cmake`, `pkg-config`, `libprotobuf-dev`, `protobuf-compiler`

Installed when the profile list matches
`stt-native|tts-python-core|linux-release|headless|desktop|all|all_dev|all_native|all_dev_native`
(always true today: the `Dockerfile` guard rejects every
`AIRUNNER_INSTALL_PROFILES` value except `linux-release`):

- `ffmpeg`, `libsndfile1`, `portaudio19-dev`, `pulseaudio`, `libasound2-dev`

Removed 2026-12-02 (dead code, no behavior change): the
`openvoice_jp|openvoice_kr|all_native|all_dev_native` branch
(`mecab`, `libmecab-dev`, `mecab-ipadic-utf8`) could never execute
because the `Dockerfile` guard above rejects every profile except
`linux-release`. The retired local-interface removal candidate is
therefore gone from the install path, not just documented.

Python toolchain (separate mutable origin):

- `ppa:deadsnakes/ppa` added via `add-apt-repository`, then unpinned
  `python3.13`, `python3.13-dev`.

## Required follow-up before container acceptance

1. Record the exact resolved versions, archive sizes, SHA-256 values and
   authenticated index identities for every retained package above.
2. ~~Remove the unreachable `mecab` branch~~ — done 2026-12-02
   (dead branch deleted from `Dockerfile`). ~~Collapse the vestigial
   `profile_match` conditional to the unconditional `linux-release` set~~
   — done 2026-12-17. Remaining: record per-package retention rationale
   for audio/build packages when pinning the offline closure.
3. Stage the retained `.deb` set before the image build and install it
   offline (`--no-download`, hash-checked), rejecting missing, changed or
   unsupported inputs before their package scripts run.
4. Preserve the CUDA/compiler dependencies and the separate libpq lock while
   doing so. Scanner or source-only results do not establish container
   acceptance; the actual image build and isolated daemon/API lifecycle
   checks run from the merged source.
