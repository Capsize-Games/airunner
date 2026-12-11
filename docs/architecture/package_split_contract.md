# Package Split Contract

This document records what each top-level package owns and how to validate
changes without blurring those boundaries.

## Ownership Contract

| Package | Primary ownership |
|---------|-------------------|
| `services/` | daemon routes, HTTP/WebSocket API surface, lifecycle, runtime orchestration, downloads, persistence, and the canonical daemon HTTP client |
| `native/` | Python launcher entry point (`airunner-native`), crash handlers, and repository path helpers |
| `scripts/` | developer tooling: test runner, install helpers, release/bundle packaging scripts, and quality reports |

The former top-level `api/`, `model/`, and desktop `src/` packages have been
removed. Shared runtime contracts, enums, settings, and bundle layout helpers
live in [`airunner-common`](https://github.com/Capsize-Games/airunner-common)
(`airunner_common.contract_enums`, `airunner_common.linux_bundle_layout`).

## Boundary Examples

- CivitAI browse, search, model-detail fetches, and download jobs belong to
  `services/`.
- The canonical daemon client lives in `airunner_services.daemon_client`, so
  the wire format stays in one place.
- URL validation and file-policy helpers live in `services/`
  (`url_safety.py`, `runtimes/file_policy.py`).

## Validation Matrix

### `services/`

Use these when changing daemon routes, workers, runtime routing, the
daemon HTTP client, or service-owned orchestration.

```bash
./venv/bin/python scripts/run_tests.py --llm-runtime-smoke
./venv/bin/python scripts/run_tests.py --stt-runtime-smoke
./venv/bin/python scripts/run_tests.py --art-runtime-smoke
./venv/bin/python scripts/run_tests.py --tts-runtime-smoke
```

Pair those with the relevant functional suite in `services/tests/` whenever the
change affects real daemon behavior.

### `native/`

Use launcher smoke checks and the functional suites that rely on bundled
sidecars.

```bash
./scripts/install.sh --help
./deployment/install_distributed.sh --help
./scripts/install.sh --sidecars always
./venv/bin/python -m pytest services/tests/test_llm_functional.py -v --timeout=900
./venv/bin/python -m pytest services/tests/test_stt_transcribe_functional.py -v --timeout=1200
```

`./scripts/install.sh --sidecars always` provisions the pinned prebuilt
sidecar bundle (see `.github/native-sidecar-version`); source builds of
the sidecars themselves live in
[Capsize-Games/airunner-native](https://github.com/Capsize-Games/airunner-native).

### `scripts/`

Use the tooling itself as its smoke surface, since it is not part of the
runtime product.

```bash
./venv/bin/python scripts/run_tests.py --unit
./venv/bin/python scripts/run_tests.py --help
```

## Functional Test Placement

Most real end-to-end tests live in `services/tests/` even when the primary code
under test spans `services/` and `native/`.

That is intentional. Those tests validate the composed product boundary:

- daemon bootstrap
- runtime loading and unloading
- real inference requests
- native sidecar resolution

Do not treat their directory placement as package ownership.

## Installer Contract

AI Runner supports two install modes and each one should remain documented and
working:

1. `dev` for repo-local editable development installs (`./scripts/install.sh`)
2. `distributed` for standalone daemon installs (`./deployment/install_distributed.sh --role daemon`; the former `gui-client` role was retired with `src/`)

Changes that affect installer scripts, bundle layout, or sidecar
resolution should update the package README files and the root README at
the same time.
