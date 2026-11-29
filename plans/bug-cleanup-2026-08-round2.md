# Plan: Close out the remaining open bug issues (2026-08, round 2)

**Audience:** the coding agent ("DeepSeek") that will implement this.
**Author:** architecture review. Read every word before touching code.

This is the second round of the same engagement as
`plans/security-bug-fixes-2026-08.md`. The security/audit issues from round 1
(#2031/#2032/#2034/#2035/#2048/#2057) are already implemented and merged; this
round takes the three `🐛 bug` issues that remain open: **#2052, #2050, #2077**.

---

## 0. How this engagement works

1. You implement the tasks below, in order, on a branch off `master`.
2. You produce `BUG_CLEANUP_ROUND2_REPORT.md` at the repo root (format in §9)
   and hand back the diff.
3. A reviewer checks the report + code against the acceptance criteria here and
   returns **PASS** or **FAIL** with a follow-up prompt.
4. Repeat until PASS.

Do not expand scope. Do not "improve" unrelated code. If a task is already
satisfied, say so with evidence (file+line) and move on — do not invent work.

---

## 1. Environment & ground rules

- Repo root: `/home/joe/Projects/airunnerdesktop`. Branch:
  `bug/close-audit-issues-round2` off `master` (currently at the `6.0.1`
  version bump / tag `v6.0.1`).
- Reuse the lean CI venv from round 1 if present, else rebuild it:
  ```bash
  python3 -m venv .venv-ci
  .venv-ci/bin/pip install -U pip 'setuptools<82' wheel
  .venv-ci/bin/pip install -e ./shared
  .venv-ci/bin/pip install -e "./services[development]"
  .venv-ci/bin/pip install -e ".[development]"
  ```
  This install has **no** `torch`/`transformers`/`langgraph` — that is what
  `Hybrid Runtime CI` uses.
- Task 3 additionally needs native build tools:
  ```bash
  sudo apt-get update
  sudo apt-get install -y cmake ninja-build mingw-w64
  ```
- One conventional commit per task (`fix(...)`, `refactor(...)`, `ci(...)`),
  each ending with:
  ```
  Co-Authored-By: <your model name> <noreply@…>
  ```
- After each task, `git status` must be clean except the intended files.
- No new entry in any package's `install_requires` without calling it out.
- Do not close GitHub issues. The report lists which become closeable.

---

## 2. Scope

### In scope (open `🐛 bug` issues)

| # | Sev | Title | State |
|---|-----|-------|-------|
| #2052 | Med | No mypy config; loose per-file shortcut; inconsistent complexity report skips | **~90% done** — one script + a CI/docs decision left |
| #2050 | Med | Logging hygiene duplicated; inconsistent `print()` usage | hygiene modules already consolidated; `get_logger`/`Logger` still duplicated; `print()` sweep not done |
| #2077 | — | Native Runtime Sidecars: Windows llama.cpp cross-compile fails (mingw-w64) | not started; stale `LLAMA_CPP_COMMIT` |

### Explicitly OUT of scope (do not touch)

- #2032 / #2034 / #2035 / #2048 / #2057 — implemented and merged in round 1;
  they are open on GitHub only because the maintainer has not clicked close.
  Not your job.
- All `🛸 enhancement` / `Internationalization` issues: #1450 (macOS), #1978
  (SenseVoice STT), #1699 / #1759 (language requests).
- PR #2022 (`setuptools>=84`) — it conflicts with the merged #2057 fix and the
  reviewer will close it. Do not rebase or merge it.

---

## 3. Task 1 — #2052: mypy shortcut + complexity report parity

**Severity: Medium.** Small residual — most of this issue is already done.

### Already done — do NOT redo
- `pyproject.toml` has a `[tool.mypy]` section (`python_version = "3.13"`,
  `ignore_missing_imports`, `follow_imports = "skip"`, `check_untyped_defs`,
  `no_implicit_optional`, per-module `ignore_errors` overrides for
  `airunner.feather_rc` and `airunner_services.vendor.*`).
- `scripts/gui_complexity_report.py` and `scripts/services_complexity_report.py`
  both have an identical `_is_generated()` (skips `*_ui.py`, `*_rc.py`) and the
  same `DEFAULT_EXCLUDES = ("build", "dist", "vendor", "__pycache__")`. The
  services script's docstring already says it "must stay identical … (issue
  #2052)".

### Residual problem
1. **`scripts/mypy_shortcut.py`** still hard-codes
   `mypy --ignore-missing-imports --follow-imports=skip <filename>` instead of
   deferring to the project `[tool.mypy]` config. So `airunner-mypy <file>`
   and a bare `mypy <file>` disagree.
2. **No CI job** runs mypy or the complexity reports, and nothing documents
   whether the complexity thresholds are advisory. Issue acceptance point 3:
   *"CI either enforces thresholds or explicitly documents them as advisory."*

### Required changes

1. **`scripts/mypy_shortcut.py`**: drop the two hard-coded flags. Run
   `python -m mypy <filename>` and let it pick up `[tool.mypy]` from
   `pyproject.toml` (mypy discovers the config from the cwd upward). Keep the
   arg-count / file-exists guards and the exit-code passthrough. Update the
   module docstring to say it now uses the project config.
   - If you believe one flag must stay (e.g. `--follow-imports=skip` for
     speed), instead set it in `[tool.mypy]` so both entry points agree — do
     **not** leave it only in the script. Note the choice in the report.

2. **Complexity-report parity — verify and lock.** Add
   `scripts/tests/test_complexity_report_parity.py` (or, if `scripts/` has no
   test dir, `services/tests/test_complexity_report_parity.py`) that imports
   both report modules and asserts:
   - `gui_complexity_report.DEFAULT_EXCLUDES == services_complexity_report.DEFAULT_EXCLUDES`
   - `_is_generated` returns the same verdict for a representative set of
     paths: `foo_ui.py`, `foo_rc.py`, `feather_rc.py`, `bar.py`,
     `x/y/baz_ui.py` — identical between the two modules.
   This makes a future divergence fail fast.

3. **CI / advisory decision.** Pick the lighter option and do it:
   - **Preferred (advisory):** add a short section to
     `docs/services-complexity-workflow.md` (or create
     `docs/complexity-and-typing.md`) stating that (a) mypy runs from the
     project `[tool.mypy]` config and is currently a **non-gating** local aid
     (`airunner-mypy <file>` / `mypy <path>`), and (b) the Radon/Xenon
     complexity reports are **advisory** artifacts, not a CI gate, with the
     command to regenerate them. Reference issue #2052.
   - **Alternative (gate):** only if trivial — add a `mypy` step to an
     existing workflow that runs `mypy --config-file pyproject.toml
     scripts/` (a small, already-clean surface) as `continue-on-error: true`.
     Do not attempt to make the whole tree type-clean.

### Acceptance criteria
- `scripts/mypy_shortcut.py` no longer passes `--ignore-missing-imports` /
  `--follow-imports=skip` on the command line (grep the file).
- `.venv-ci/bin/python -m mypy scripts/mypy_shortcut.py` and
  `.venv-ci/bin/python scripts/mypy_shortcut.py scripts/mypy_shortcut.py`
  produce the **same** exit behaviour (both use the config).
- The new parity test passes in `.venv-ci` and would fail if either script's
  skip rule changed.
- A committed docs section states the mypy + complexity CI stance (advisory or
  gating), referencing #2052.

---

## 4. Task 2 — #2050: one logger, no stray `print()`

**Severity: Medium.** The hygiene helpers are already consolidated; the
`get_logger`/`Logger` implementation is not, and `print()` is used for
instrumentation across both trees.

### Already done — do NOT redo
- `shared/airunner_common/logging_utils.py` is canonical for the hygiene
  filter + `configure_headless_logging` / `configure_noisy_loggers` /
  `log_method_entry_exit`.
- `src/airunner/utils/application/log_hygiene.py`,
  `src/airunner/utils/application/logging_utils.py`,
  `services/src/airunner_services/utils/application/log_hygiene.py`,
  `services/src/airunner_services/utils/application/logging_utils.py`
  are already thin re-export shims of the shared module. Leave them.

### Residual problem
1. **`get_logger.py` is duplicated and drifted.**
   `src/airunner/utils/application/get_logger.py` (138 lines) and
   `services/src/airunner_services/utils/application/get_logger.py` (170 lines)
   each define their own `Logger` class + `get_logger()` factory. The services
   copy has extra file-handler / base-path logic and reads
   `airunner_services.database.models.path_settings.PathSettings`; the GUI copy
   does not. 31 GUI + 123 services modules import `get_logger`.
2. **`print()` instrumentation.** Non-test, non-vendor counts at time of
   writing: **~83** under `src/airunner`, **~231** under `services/src`. Issue
   acceptance: *"`grep -rn "print(" src/airunner` yields only intentional CLI
   output."*

### Part 2A — consolidate `get_logger`

1. **Canonical implementation** in `shared/airunner_common/` — either extend
   `logging_utils.py` or add `shared/airunner_common/get_logger.py`. It must
   **not** import `airunner` or `airunner_services` (shared is the base
   layer). The services-only "resolve log base path from `PathSettings`"
   behaviour must be injectable, not hard-wired:
   ```python
   # shared/airunner_common/get_logger.py
   _log_base_path_resolver: Callable[[], str] | None = None

   def set_log_base_path_resolver(fn: Callable[[], str]) -> None:
       """Register an app-specific resolver for the persistent log dir.
       Called once at startup by the GUI / services layer."""

   def _resolve_log_base_path() -> str:
       if _log_base_path_resolver is not None:
           try:
               return os.path.expanduser(_log_base_path_resolver())
           except Exception:
               pass
       return os.path.expanduser(_default_log_base_path())  # env / AIRUNNER_BASE_PATH
   ```
   Fold in the union of both current implementations' behaviour: env-var log
   level, `LogHygieneFilter` on every handler, console handler always, file
   handler when `AIRUNNER_SAVE_LOG_TO_FILE=1`, `AIRUNNER_FLATPAK` /
   `XDG_DATA_HOME` handling, `0o700` log dir, fail-safe on handler setup
   errors. Keep the public surface: `Logger` class (if callers use it
   directly — grep) and `get_logger(name, level=None) -> Logger`.

2. **GUI + services `get_logger.py` become shims**:
   ```python
   from airunner_common.get_logger import Logger, get_logger  # noqa: F401
   ```
   plus, where each app wants the `PathSettings`-based resolver, a one-time
   `set_log_base_path_resolver(...)` call wired into that app's existing
   startup path (find where `configure_headless_logging()` or the app bootstrap
   runs — do not invent a new bootstrap). The GUI has no `PathSettings`
   resolver today, so the GUI shim may just re-export.

3. All existing imports must keep working unchanged. Note the **dominant**
   form is `from airunner_services.utils.application import get_logger` (102×)
   / `from airunner.utils.application import get_logger` (23×) — i.e. via each
   `utils/application/__init__.py`, which currently re-exports from
   `.get_logger`. Keep that `__init__.py` re-export line (now pointing at the
   shim) so those imports resolve. Direct
   `…get_logger import get_logger` (22×) also keeps working. `Logger` is not
   imported directly anywhere (grep) — still export it from the shim for
   safety. 31 GUI + 123 services files import `get_logger`; none should need
   an edit.

### Part 2B — `print()` sweep

Rule for every non-test, non-vendor `print(` occurrence under `src/airunner`
and `services/src`:

- **Instrumentation / debug / status** (`print(f"...")`, `print("got here")`,
  dumping a variable) → replace with a module-level
  `logger = get_logger(__name__)` call at the right level
  (`logger.debug` / `logger.info` / `logger.warning` / `logger.error`).
  Reuse an existing `logger` in the module if one is defined.
- **Genuine CLI stdout** (a `bin/` entry point, an
  `if __name__ == "__main__"` help/usage text, a `scripts/` tool's report
  output, argparse `--help`-adjacent prints, progress meant for a terminal
  user) → keep, and add a trailing comment `# intentional CLI output` on the
  line (or a one-line comment above a block) so the guard test can whitelist
  it.
- **`traceback.print_exc()` / `print(..., file=sys.stderr)` in an except** →
  prefer `logger.exception(...)`; if it must stay for a CLI, mark it
  `# intentional CLI output`.

Add a guard test `services/tests/test_no_stray_print.py` that walks
`src/airunner` (required) and asserts every `print(` line either is in a file
under a whitelisted CLI path (`bin/`, `scripts/`) **or** carries the
`# intentional CLI output` marker on that line or the line above. Do the same
sweep for `services/src` and extend the test to cover it; if a handful of
`services/src` prints are genuinely ambiguous, list them in the report with
your reasoning rather than force-converting.

### Acceptance criteria
- **2A:** exactly one `Logger`/`get_logger` implementation lives in
  `shared/airunner_common`; both `get_logger.py` modules are shims (no
  `class Logger` / `def get_logger` body outside shared — grep). `import
  airunner`, `import airunner_services`, and
  `.venv-ci/bin/python -c "from airunner.utils.application.get_logger import
  get_logger; get_logger('t').info('ok')"` all succeed. No import cycle
  (`shared` imports neither app package).
- **2B:** `grep -rn "print(" src/airunner --include="*.py" | grep -v
  "/tests/"` — every remaining line is under `bin/`/`scripts/` or carries the
  `# intentional CLI output` marker. The guard test enforces this and passes
  in `.venv-ci`.
- The `services/src` sweep is done to the same standard (ambiguous cases
  itemised in the report, not silently left).
- No behaviour change to logging output format/levels for existing
  `logger.*` calls. Existing logging tests still pass:
  `.venv-ci/bin/python -m pytest -q -k "log or logger or hygiene"`.
- Full lean contract suite still green (see §9).

---

## 5. Task 3 — #2077: fix the Windows sidecar cross-compile

**Severity: bug / distribution / windows.** The
`native-runtime-sidecars.yml` `build-sidecars (windows)` job fails
cross-compiling `llama.cpp` with mingw-w64.

### Root cause (from the issue)
`ggml_thread_apply_priority()` in `ggml/src/ggml-cpu/ggml-cpu.c` uses
`THREAD_POWER_THROTTLING_STATE` / `THREAD_POWER_THROTTLING_CURRENT_VERSION` /
`THREAD_POWER_THROTTLING_EXECUTION_SPEED`, which the mingw-w64 headers on
`ubuntu-latest` do not declare. The pinned revision is stale:

`native/runtime_sidecars/runtime_pins.env`:
```
LLAMA_CPP_COMMIT=71a81f6fcc2c7e4bf17c3c2484c9498358d173b2
LLAMA_CPP_VERSION=b8688
```

`llama-cpp-python` (the Python bindings) vendors its own llama.cpp copy and is
**not** affected by this pin — this pin only builds the standalone
`llama-server` sidecar binary. So bumping it is decoupled from the
`llama-cpp-python==0.3.21` pin.

### Required changes

1. **Research the upstream fix.** In the `llama.cpp` history, find the
   commit/PR that makes `ggml_thread_apply_priority` compile under mingw-w64
   (upstream added a guard / fallback declaration for the thread
   power-throttling API). Pick the **oldest tag/build number at or after that
   fix** so the bump is minimal. Record the upstream commit URL + build number
   in the report.

2. **Update `native/runtime_sidecars/runtime_pins.env`**: set
   `LLAMA_CPP_COMMIT` and `LLAMA_CPP_VERSION` to the chosen revision. Leave
   `whisper.cpp` pins alone unless its Windows build also fails during your
   verification (§ below) — if it does, apply the same minimal-bump approach
   and document it.

3. **`native-runtime-sidecars.yml`**: add `fail-fast: false` under the
   `strategy:` block so a Windows failure no longer cancels the Linux job
   (and vice-versa).

4. **Verify locally — BOTH platforms.** With `cmake ninja-build mingw-w64`
   installed:
   ```bash
   ./scripts/build_runtime_sidecars.sh --clean --target-platform linux
   ./scripts/build_runtime_sidecars.sh --clean --target-platform windows
   ```
   Both must produce a `llama-server` (`.exe` for windows) under
   `build/runtime-sidecars/<platform>/`. Paste the tail of each build + the
   resulting `ls -la` into the report. If the Windows build still fails on a
   *different* error after the bump, iterate the pin forward (minimally) until
   it links, and document every step.

5. **Server-contract sanity.** The runtime that launches the sidecar expects
   a `llama-server` with a compatible CLI/HTTP surface
   (`AIRUNNER_LLAMA_SERVER_BIN`, `native/runtime_sidecars/...`). Grep the
   sidecar launch code for the flags/endpoints it passes and confirm the
   bumped `llama-server --help` still accepts them. Note any flag that
   changed; if one was removed/renamed upstream, fix the launcher call and
   document it. If nothing changed, say so.

### Verification limits (state this in the report)
Local cross-compilation with the same mingw-w64 toolchain the runner uses is
the primary proof. The definitive check is the CI workflow itself — the
maintainer should run it post-merge:
```
gh workflow run "Native Runtime Sidecars" --ref bug/close-audit-issues-round2
```
Your report must include that command and the expected outcome (both matrix
legs green) as the hand-off step.

### Acceptance criteria
- `runtime_pins.env` `LLAMA_CPP_COMMIT` / `LLAMA_CPP_VERSION` bumped to a
  documented mingw-safe upstream revision (commit URL in the report).
- `native-runtime-sidecars.yml` has `fail-fast: false` on the matrix.
- Local `./scripts/build_runtime_sidecars.sh --clean --target-platform
  windows` **and** `--target-platform linux` both succeed, with pasted
  evidence (build tail + `ls -la` of the output dir showing `llama-server` /
  `llama-server.exe`).
- Sidecar-launch flag/endpoint check done; any launcher change documented.
- Report includes the `gh workflow run` hand-off command.

---

## 6. (nothing) — issues deliberately not in this plan

- **#2077 whisper.cpp**: only touch if it breaks during Task 3 verification.
- **Full-tree mypy strictness**: out — #2052 only asks for a config (exists) +
  consistent tooling. Do not try to make the tree type-clean.
- **Structured logging / log routing redesign**: out — #2050 asks for one
  implementation + no stray `print()`, nothing more.

---

## 9. Report format — `BUG_CLEANUP_ROUND2_REPORT.md`

1. **Branch & commits** — name + `git log --oneline master..HEAD`.
2. **Per task (1–3):**
   - Status: `DONE` / `NO CHANGE NEEDED` / `PARTIAL` (+ why).
   - Files changed (path — one-line what).
   - Every acceptance bullet quoted, marked ✅/❌, with pasted evidence
     (command output, file+line, grep counts before/after).
   - New tests: names + what they prove.
3. **Test evidence** — paste, run in `.venv-ci`:
   ```
   .venv-ci/bin/python -m pytest \
     services/tests/test_service_bootstrap.py \
     services/tests/test_secret_storage.py \
     services/tests/test_model_load_security.py \
     services/tests/test_tool_sandbox_security.py \
     services/tests/test_dependency_constraints.py \
     services/tests/test_no_stray_print.py \
     services/tests/test_complexity_report_parity.py \
     -q
   ```
   plus `-k "log or logger or hygiene"`, plus
   `.venv-ci/bin/python -c "import airunner; import airunner_services;
   from airunner.utils.application.get_logger import get_logger;
   get_logger('t').info('ok'); print('imports-ok')"`, plus the Task 3
   build tails.
4. **`print()` census** — before/after counts for `src/airunner` and
   `services/src`; the list of lines kept as `# intentional CLI output`
   (grouped by file); any ambiguous `services/src` cases with reasoning.
5. **Issues now closeable** — #s with one line of evidence each.
6. **Deferred / follow-ups** — incl. the Task 3 `gh workflow run` hand-off.
7. **Risk notes** — anything a reviewer should look at hard (logging is
   load-bearing; call out any handler/level/format change).

Do not claim an acceptance bullet is met without pasted evidence.

---

## 10. Definition of done (all must hold)

- [ ] Tasks 1–3 each `DONE` / `NO CHANGE NEEDED` with evidence.
- [ ] `.venv-ci` run of the §9.3 test list — all pass; new guard tests pass.
- [ ] `import airunner` + `import airunner_services` + a `get_logger(...)` call
      all succeed; `shared` imports neither app package (no cycle).
- [ ] `grep -rn "print(" src/airunner --include=*.py | grep -v /tests/` — only
      `bin/`/`scripts/` or `# intentional CLI output` lines remain.
- [ ] Exactly one `class Logger` / `def get_logger` body (in
      `shared/airunner_common`); the two `get_logger.py` are shims.
- [ ] `runtime_pins.env` bumped; both local sidecar builds succeed;
      `native-runtime-sidecars.yml` has `fail-fast: false`.
- [ ] `git diff master..HEAD` touches only files implied by this plan
      (+ new tests + `BUG_CLEANUP_ROUND2_REPORT.md`).
- [ ] No new `install_requires` entry anywhere.
- [ ] Report complete per §9.
