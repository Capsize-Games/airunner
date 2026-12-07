# Layered Product Architecture

This document describes the AI Runner package layout and ownership boundaries
between packages. The former PySide6 desktop client (`src/`) and earlier
top-level `api/` and `model/` packages were retired; the supported product path
in this repository is the `native/` launcher and `services/` headless daemon.

## Package Map

```mermaid
flowchart LR
    User[Client / Operator] --> Native[native/ launcher]
    Native --> Daemon[services/ headless daemon]
    Native --> Sidecars[llama.cpp and whisper.cpp sidecars]
    Daemon --> Sidecars
    Daemon --> Scripts[scripts/ tooling]
    Daemon --> Data[(AIRUNNER_BASE_PATH)]
```

## Package Responsibilities

| Package | Owns | Does not own |
|---------|------|--------------|
| `services/` | daemon entry points, FastAPI server, WebSocket endpoints, runtime registry, downloads, persistence, migrations, domain state routes, modality orchestration, and the canonical daemon HTTP client | frontend UI behavior and client-local preferences |
| `native/` | Python launcher entry point (`airunner-native`), crash handlers, and repository path helpers | modality orchestration and UI logic |
| `scripts/` | developer tooling: test runner, install helpers, release/bundle packaging scripts, and quality reports | runtime product behavior |
| `airunner-common` (external repo) | shared runtime contracts and enums (`airunner_common.contract_enums`), settings, logging, and bundle layout helpers | daemon HTTP routes and runtime workers |
| `airunner-native` (external repo) | `llama.cpp` and `whisper.cpp` sidecar builds and release bundles | Python service orchestration |

Shared runtime contracts and enums live in `airunner_common.contract_enums`,
and the canonical daemon HTTP client lives in `airunner_services.daemon_client`.

## Runtime Paths

### Headless path

1. `services/` starts the daemon directly (`airunner-daemon` or `airunner-headless`).
2. `services/` owns the daemon HTTP/WebSocket surface and domain state operations such as `/api/v1/state/<domain>/<ModelName>`.
3. Native sidecars (`llama.cpp` and `whisper.cpp`) are supervised through the runtime registry.

### Launcher and installed product path

1. `native/` provides the `airunner-native` launcher entry point, which installs crash handlers and dispatches to `airunner_services.bin.airunner_headless`.
2. `services/` is installed as a Python package alongside `airunner-common`.
3. `airunner_common.linux_bundle_layout` resolves the runtime layout and bundled sidecars.

## Validation Surface

AI Runner uses a layered validation strategy:

- package-local unit or smoke coverage for focused changes
- daemon runtime smoke commands from `scripts/run_tests.py`
- real daemon-backed end-to-end suites under `services/tests/`

The validation matrix for each package lives in
[package_split_contract.md](package_split_contract.md).
