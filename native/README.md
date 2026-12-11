# Native

The `native/` package owns AI Runner's Python launcher entry point, crash
handlers, and repository path helpers.

AI Runner runs as a headless Python service directly from installed Python
packages. There is no compiled C++ launcher and no desktop GUI in this
repository (the former PySide6 `src/` client was retired on 2026-10-25).

The `llama.cpp` and `whisper.cpp` sidecar binaries are built in a separate
repository, [Capsize-Games/airunner-native](https://github.com/Capsize-Games/airunner-native),
using a CMake/Ninja toolchain on its own release cadence.
`./scripts/install.sh` downloads the pinned sidecar bundle from there (see
`.github/native-sidecar-version` at the repo root for the pinned tag).

```mermaid
flowchart LR
	Python[airunner_native launcher] --> Services[services/ daemon entry points]
	Services --> Sidecars[llama.cpp / whisper.cpp sidecars]
	Sidecars -.pinned bundle from.-> NativeRepo[Capsize-Games/airunner-native]
	Python --> RepoPaths[repo path and crash helpers]
```

## What This Package Owns

- the `airunner-native` launcher entry point provided by `airunner_native.launcher`
  (dispatches to `airunner_services.bin.airunner_headless`)
- process crash handlers (`airunner_native.crash_handler`)
- repository path helpers (`airunner_native.repo_paths`)

Runtime layout and early torch/allocator helpers live in `airunner-common`
(`airunner_common.linux_bundle_layout` and `airunner_common.startup_env`).

Importable native code lives under `native/src/airunner_native/`.

The architecture audit and package map are tracked in
[docs/architecture/architecture-complexity-audit.md](../docs/architecture/architecture-complexity-audit.md)
and
[docs/architecture/layered_product_architecture.md](../docs/architecture/layered_product_architecture.md).

## Installation

AIRunner is installed as Python packages:

```bash
# repo-local developer install
./scripts/install.sh

# distributed daemon install (only role; gui-client was removed)
./deployment/install_distributed.sh --role daemon
```

For isolated native tooling work in a checkout, install the split package
stack first and then install `native/` in editable mode:

```bash
python -m venv venv
source venv/bin/activate
pip install --upgrade pip setuptools wheel
pip install -e ./services
pip install -e ./native[development]
```

Worktrees: pytest pins imports to the checkout under test (issue #2246),
so running the suite from a worktree with another checkout's venv still
exercises the worktree's sources. That pin only applies under pytest;
running the launcher or sidecar builds from a worktree needs that
checkout's own editable install (or its own venv as above).

## Test Running

Native changes are validated through the launcher smoke path (the Python
launcher entry point) plus the daemon-backed functional suites that consume
the built sidecars:

```bash
./scripts/install.sh --help
./deployment/install_distributed.sh --help
./venv/bin/python -m pytest services/tests/test_llm_functional.py -v --timeout=900
./venv/bin/python -m pytest services/tests/test_stt_transcribe_functional.py -v --timeout=1200
```

`./scripts/install.sh --sidecars-cuda` stages the pinned prebuilt CUDA profile
(`.github/native-cuda-profile-pin.json`) alongside the CPU sidecars using
`scripts/stage_native_runtime_payload.py`. Building sidecars from source
happens in [Capsize-Games/airunner-native](https://github.com/Capsize-Games/airunner-native).

Use the package split contract in
[docs/architecture/package_split_contract.md](../docs/architecture/package_split_contract.md)
when a launcher or installer change affects the wider package matrix.
