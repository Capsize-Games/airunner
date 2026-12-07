# Complexity & Typing Tooling (issue #2052)

This page documents the project's current stance on static type checking and
code-complexity reporting. It exists so the tooling is consistent and its
non-gating role is explicit.

## mypy: configured, non-gating local aid

The mypy configuration lives in the project [`[tool.mypy]`](../pyproject.toml)
section (`python_version = "3.13"`, `ignore_missing_imports`,
`follow_imports = "skip"`, `check_untyped_defs`, `no_implicit_optional`, and
a per-module `ignore_errors` override for `airunner.feather_rc`). That section
is the single source of truth for mypy flags.

Two equivalent invocations both resolve that configuration from the repo root:

```bash
# Shortcut script:
python scripts/mypy_shortcut.py <file>

# Bare mypy, from the repo root:
mypy <path>
```

`scripts/mypy_shortcut.py` intentionally passes **no** flags on the command
line; mypy discovers `[tool.mypy]` from the current working directory upward,
so the shortcut and bare `mypy` always agree.

**Status: mypy is a non-gating local aid.** It is not enforced in CI, and the
whole tree is not expected to be type-clean. Run it per-file while editing;
do not block merges on it.

## Complexity reports: advisory artifacts

The complexity report script is **advisory**: it surfaces hotspots for
human review and is not a CI gate. The `Thresholds` dataclass values and the
`--max-*` / `--min-mi` flags are guidance, not enforcement.

Install `radon` (and optionally `xenon`) in the active environment, then run
the report from the repo root:

```bash
uv pip install radon xenon
python scripts/services_complexity_report.py
```

Outputs are written under `build/services_complexity/` (gitignored).

The script skips generated modules (`_is_generated`: `*_ui.py`,
`*_rc.py`) and default excludes (`build`, `dist`, `vendor`,
`__pycache__`). Parity is locked by
`services/tests/test_complexity_report_parity.py`.
