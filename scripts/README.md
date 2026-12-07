# Scripts

The `scripts/` directory holds developer, code-quality, and release-packaging
tooling for repository checkouts. It is not packaged as part of the runtime
product.

## What This Directory Owns

- **Test runner (`run_tests.py`)**: drives the services unit suite (`--unit`)
  and runtime smoke suites (`--llm-runtime-smoke`, `--stt-runtime-smoke`,
  `--art-runtime-smoke`, `--art-service-runtime`, `--tts-runtime-smoke`).
  Evaluation suites live in
  [Capsize-Games/airunner-eval](https://github.com/Capsize-Games/airunner-eval),
  and `--eval` points there.
- **Developer install helpers (`install.sh`, `install_helpers.sh`,
  `stage_native_runtime_payload.py`)**: create or refresh a repo-local editable
  environment (`./venv` by default) and stage the pinned `llama.cpp` and
  `whisper.cpp` sidecar bundle from
  [Capsize-Games/airunner-native](https://github.com/Capsize-Games/airunner-native)
  (with an optional pinned CUDA profile via `--sidecars-cuda`).
- **Code-quality, contract, and security tooling**: `code_quality_report.py`,
  `coverage_report.py`, `services_complexity_report.py`,
  `services_dead_code_scanner.py`, `check_dead_modules.py`,
  `check_import_boundaries.py`, `services_check_unused_imports.py`,
  `remove_unused_imports.py`, `mypy_shortcut.py`,
  `check_third_party_notices.py`, `export_openapi_contract.py`, and
  `security_audit.sh`.
- **Content-safety policy tooling (`build_policy_terms.py`)**: generates the
  hashed content-safety policy data file out of band from an external plaintext
  term list, and verifies and stages signed release artifacts with
  `--stage-release`.
- **Linux bundle and release packaging tooling**: driven by
  [`packaging/linux/services-bundle-spec.toml`](../packaging/linux/services-bundle-spec.toml)
  (or
  [`packaging/linux/services-core-bundle-spec.toml`](../packaging/linux/services-core-bundle-spec.toml)
  via `--spec`), including `assemble_linux_bundle.py` (with
  `linux_bundle_assemble.py`), `inspect_linux_bundle.py` (with
  `linux_bundle_checks.py` and `linux_bundle_gates.py`), candidate packaging
  and release gates (`linux_candidate_artifact.py`, `artifact_runtime_gate.py`,
  `check_artifact_imports.py`, `check_release_identity.py`,
  `check_reviewed_release_inputs.py`), input and notice stagers (`stage_*.py`,
  `dependency_notices.py`, `collect_runtime_dependency_notices.py`,
  `build_python_distributions.py`), and CORE Debian release and smoke helpers
  (`prepare_core_release_assets.py`, `core_debian_candidate_smoke.sh`,
  `core_debian_upgrade_smoke.sh`).
- **Local development orchestration**: `run.sh` and `scripts/dev/`
  (`run_services.sh`, `test_services.sh`, `stop_services.sh`; `run_gui.sh` is a
  retired stub that exits non-zero).
- **Video setup and benchmark helpers**: `ltx_setup.sh` and `ltx_benchmark.py`
  for local LTX video weight setup and daemon benchmark runs.
- **Tooling tests (`scripts/tests/`)**: pytest coverage for the packaging,
  staging, notice, and code-quality scripts.

Package ownership and architecture boundaries are documented in
[docs/architecture/layered_product_architecture.md](../docs/architecture/layered_product_architecture.md)
and
[docs/architecture/package_split_contract.md](../docs/architecture/package_split_contract.md).

## Usage

Run the services unit suite from a repository checkout (replace
`./venv/bin/python` with `.venv/bin/python` if you created your environment
with `uv`):

```bash
./venv/bin/python scripts/run_tests.py --unit
```

Run the test suite for the tooling scripts:

```bash
./venv/bin/python -m pytest scripts/tests/ -q
```

Regenerate the content-safety policy data file from a plaintext term list kept
outside the repository (the default input lives under the gitignored `tmp/`
directory; never commit the plaintext list):

```bash
./venv/bin/python scripts/build_policy_terms.py --input tmp/policy_terms_source.txt
```

See `./venv/bin/python scripts/run_tests.py --help` for the full set of test
targets.
