# API and Model Consolidation Notes

This note records the consolidation of the removed top-level `api/` and
`model/` wrapper packages into the active package layout.

## Current State

The top-level `api/`, `model/`, and desktop `src/` packages have been removed.

- [`airunner-common`](https://github.com/Capsize-Games/airunner-common) owns
  shared runtime contracts and enums (`airunner_common.contract_enums`) along
  with shared settings and layout helpers.
- `services/` owns the live FastAPI and WebSocket daemon surface,
  transport-neutral runtime envelopes, runtime helpers, and the canonical
  daemon HTTP client (`airunner_services.daemon_client`).
- `native/` owns the Python launcher entry point (`airunner-native`), crash
  handlers, and repository path helpers.

## Completed Slices

### `airunner-common`

- shared runtime contract enums in `airunner_common.contract_enums`
- shared settings, logging, and runtime layout helpers

### `services/`

- transport-neutral runtime envelopes
- runtime helper modules and orchestration
- the canonical daemon HTTP client in `airunner_services.daemon_client`
- FastAPI and WebSocket daemon routes

## Ongoing Principles

1. Keep shared runtime contract enums in `airunner_common.contract_enums`.
2. Keep transport-neutral runtime envelopes, daemon orchestration, and the
   HTTP/WebSocket server in `services/`.
3. Keep the canonical daemon client in `airunner_services.daemon_client`.
4. Avoid recreating wrapper packages that forward one layer into another.

## Validation Gates

Use these checks when changing the split surfaces:

```bash
./venv/bin/python -m pytest services/tests/test_service_bootstrap.py -v
./venv/bin/python scripts/run_tests.py --llm-runtime-smoke
./venv/bin/python scripts/run_tests.py --stt-runtime-smoke
./venv/bin/python scripts/run_tests.py --tts-runtime-smoke
```

Use the daemon-backed functional suites in `services/tests/` whenever a change
crosses package boundaries in a way that could affect the composed product.
