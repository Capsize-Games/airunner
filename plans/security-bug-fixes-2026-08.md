# Plan: Close out the open security & bug issues (2026-08)

**Audience:** the coding agent ("DeepSeek") that will implement this.
**Author:** architecture review. Read every word before touching code.

---

## 0. How this engagement works

1. You (DeepSeek) implement the tasks below, in order, on a branch off `master`.
2. You produce a **summary + report** (format in §9) and hand back the diff.
3. A reviewer checks the report + code against the acceptance criteria here and
   returns **PASS** or **FAIL** with a follow-up prompt.
4. Repeat until PASS.

Do **not** expand scope. Do **not** "improve" unrelated code. If a task turns
out to be already satisfied, say so in the report with evidence (file+line) and
move on — do not invent work.

---

## 1. Environment & ground rules

- Work in the repo root: `/home/joe/Projects/airunnerdesktop`.
- Branch: `security/close-audit-issues-2026-08` off `master`.
- Python: 3.13. Build a **lean venv** that matches CI and run tests there:
  ```bash
  python3 -m venv .venv-ci
  .venv-ci/bin/pip install -U pip setuptools wheel
  .venv-ci/bin/pip install -e ./shared
  .venv-ci/bin/pip install -e "./services[development]"
  .venv-ci/bin/pip install -e ".[development]"
  ```
  This install has **no** `torch` / `transformers` / `langgraph` (the
  `llm-native` extra). That is deliberate — it is what `Hybrid Runtime CI`
  uses. Several existing security tests currently `skip` here; fixing that is
  Task 5.
- Never introduce a new runtime dependency without calling it out in the report.
- One conventional commit per task (`fix(...)`, `test(...)`, `ci(...)`), each
  ending with:
  ```
  Co-Authored-By: <your model name> <noreply@…>
  ```
- After each task: `git status` must be clean except for the intended files.
- Do not close GitHub issues yourself. The report lists which issues become
  closeable.

---

## 2. Scope

### In scope (open issues)

| # | Sev | Title | State |
|---|-----|-------|-------|
| #2031 | High | `trust_remote_code=True` + pickle/`torch.load` on downloaded models | **partially fixed**, residual in tokenizer loader |
| #2032 | Med | Bypassable custom-tool `exec()` sandbox / weak validator | **partially fixed**, validator is a substring deny-list |
| #2034 | Med | LNA local server permissive CORS | **code fixed**, missing UI warning + regression test |
| #2035 | Med | Plaintext API keys at rest | **fixed**, needs verification + GUI-path audit |
| #2057 | Med | `pip check` fails: torch needs `setuptools<82`, venv has 84 | not started |
| #2048 | High | Duplicated modules with no drift guard | not started; two pairs have **already drifted** |

### Explicitly OUT of scope (do not touch)

- #2050 (logging hygiene / `print()`), #2052 (mypy config — already has a
  baseline in `pyproject.toml`), #2077 (Windows native sidecar cross-compile —
  toolchain issue, separate effort), and all `enhancement` / language issues
  (#1978, #1759, #1699, #1450).
- The already-completed parts of #2031/#2032/#2034/#2035 (see each task's
  "Already done — do NOT redo").

---

## 3. Task 1 — #2031: gate the tokenizer `trust_remote_code` fallbacks

**Severity: High.** This is the only remaining unrestricted remote-code path
in model loading.

### Already done — do NOT redo
- `melo/text/language_base.py` uses `_SafeG2PUnpickler` (primitive types only);
  no bare `pickle.load`.
- All `torch.load(...)` calls pass `weights_only=True` (openvoice, melo,
  `openvoice_model_manager.py`, `se_extractor.py`).
- `zimage_text_encoder_loader_helper.py`, `zimage_tokenizer.py`,
  `quantization_mixin.py`, `model_loader_mixin.py`,
  `rag_properties_mixin.py` pass `trust_remote_code=False`.
- `application_settings.trust_remote_code` column exists (`Boolean`,
  `default=False`) — **it is currently never read.**
- `services/tests/test_model_load_security.py` exists.

### Residual problem
`services/src/airunner_services/llm/managers/mixins/tokenizer_loader_mixin.py`
has three `trust_remote_code=True` call sites:

| Method | `trust_remote_code=True` at line | Current behaviour |
|--------|------|-------------------|
| `_load_model_config` (def L132) | **L144** | **Unconditional** `AutoConfig.from_pretrained(..., trust_remote_code=True)` — runs on every tokenizer load, not a fallback. |
| `_load_tokenizer_with_trust_remote_code` (def L54) | **L80** | Scoped fallback after a `False` attempt fails; not user-gated. |
| `_load_slow_tokenizer` (def L90) | **L110** | Scoped fallback; not user-gated. |

(Line numbers as of `master` @ the time of writing — re-grep `trust_remote_code=True`
in that file to confirm before editing.)

Issue #2031 proposed fix #1: *"require an explicit, per-repo user opt-in
(persisted + shown in the UI) before any `True` fallback."* The persisted flag
already exists; wire it in and fail closed.

### Required changes

1. **New helper** — `airunner_services` module that resolves the opt-in once:
   `services/src/airunner_services/llm/managers/mixins/tokenizer_loader_mixin.py`
   (or a small sibling module if cleaner). Add:
   ```python
   def _remote_code_allowed() -> bool:
       """True only if the user has explicitly opted into executing remote
       model code (ApplicationSettings.trust_remote_code). Fail closed on any
       error (missing row, no DB, etc.)."""
   ```
   Read `ApplicationSettings` through the existing services settings accessor
   (look at how other mixins read `application_settings`; do not open a raw
   sqlite connection). Wrap in try/except → `return False`.

2. **`_load_model_config`**: try `trust_remote_code=False` first. Only if that
   raises **and** `_remote_code_allowed()` is `True`, retry with `True`. If the
   flag is `False`, let the `False` attempt's exception propagate (the caller
   already has `_handle_tokenizer_error`).

3. **`_load_tokenizer_with_trust_remote_code`** and **`_load_slow_tokenizer`**:
   at the top, `if not _remote_code_allowed(): raise <the original error>` (or
   a clear `RuntimeError("Model requires remote code; enable "
   "'Trust remote code' in settings to load it.")`). Never call
   `from_pretrained(..., trust_remote_code=True)` when the flag is `False`.

4. **Keep the justification comments** (the source-scan test in Task 5 / the
   existing `test_trust_remote_code_disabled_by_default` requires every
   remaining `trust_remote_code=True` literal to have a `trust_remote_code`
   comment within 6 lines above it).

5. **UI**: confirm `ApplicationSettings.trust_remote_code` is surfaced in the
   GUI. Search `src/airunner` for a settings widget checkbox. If one exists,
   note it in the report (file+line). If not, add a checkbox to the LLM/model
   settings widget with a label like *"Trust remote code from model repos
   (unsafe — runs arbitrary Python)"* wired to that setting via the existing
   settings-binding pattern. Do not build new infra — mirror a sibling
   checkbox.

### Acceptance criteria
- `grep -rn "trust_remote_code=True" services/src/airunner_services` — every hit
  is either (a) inside a branch guarded by `_remote_code_allowed()` returning
  `True`, or (b) in a comment. No unconditional `True`.
- With `trust_remote_code = False` (default), a tokenizer/config load that
  needs remote code raises/fails — it does **not** silently execute remote code.
- New tests in `services/tests/test_model_load_security.py`:
  - `_remote_code_allowed()` returns `False` when the setting is False / when
    settings are unavailable.
  - `_load_model_config` does not pass `trust_remote_code=True` when the flag
    is False (patch `AutoConfig.from_pretrained` with a spy; assert kwargs).
  - The two fallback methods raise instead of calling `from_pretrained` with
    `trust_remote_code=True` when the flag is False.
- These tests run (not skip) in the lean venv — see Task 5.
- `test_model_load_security.py` still passes in full (`.venv-ci`).

---

## 4. Task 2 — #2032: real validation for custom tool code

**Severity: Medium.** The `exec()` gate works; the *validator* that decides
`safety_validated` is trivially bypassable.

### Already done — do NOT redo
- `ToolManager` refuses to compile/execute any tool whose
  `safety_validated` is not `True` (`tool_manager.py:201, 227`).
- `_enforce_tool_safety` / `_enforce_tool_code_values` in
  `api/routes/persistence_mutations.py` re-run validation on every create /
  bulk update and overwrite any caller-supplied `safety_validated`.
- `LLMTool.validate_and_persist()` sets the flag only after a real pass.
- `code_sandbox.py` docstring is honest ("NOT a security boundary").
- `services/tests/test_tool_sandbox_security.py` exists.

### Residual problem
`LLMTool.validate_code_safety()`
(`services/src/airunner_services/database/models/llm_tool.py:51`) is a
lowercased-substring deny-list:
```python
dangerous_imports = ["os.system","subprocess","eval(","exec(","__import__","open(","rm ","shutil"]
```
- **False negatives:** `().__class__.__mro__[1].__subclasses__()`,
  `getattr(x, "__globals__")`, `breakpoint()`, `\x65val`, import via
  `__builtins__`, obfuscated names — all pass.
- **False positives:** a legitimate tool with the substring `open(` in a
  string, or a variable named `subprocess_result`, is rejected.

The issue's acceptance criterion — *"A test proves restricted builtins cannot
escape the sandbox (or the sandbox is removed)"* — is not met.

### Required changes

1. **Replace `validate_code_safety` with an AST analyzer.** Parse with
   `ast.parse(self.code)`; on `SyntaxError` → `(False, "…")`. Walk the tree
   and reject (return `(False, <specific reason>)`) on any of:
   - `ast.Import` / `ast.ImportFrom` (any import at all).
   - `ast.Call` to a `Name` in a denylist:
     `exec, eval, compile, __import__, getattr, setattr, delattr, globals,
     locals, vars, open, input, breakpoint, help, memoryview`.
   - `ast.Attribute` whose `attr` is a dunder (starts and ends with `__`),
     e.g. `__class__, __bases__, __subclasses__, __mro__, __globals__,
     __builtins__, __code__, __closure__, __dict__, __reduce__,
     __getattribute__, __import__`.
   - `ast.Name` whose `id` is `__builtins__` or `__loader__`.
   - `ast.Attribute` chains reaching `os`, `sys`, `subprocess`, `shutil`,
     `socket`, `ctypes`, `pathlib`, `importlib` roots (defence in depth even
     though imports are already blocked).
   Keep the existing `@tool` decorator requirement.
   Return **specific** messages (`"import statements are not allowed"`,
   `"attribute access to '__class__' is not allowed"`, …) — the existing
   `test_validate_tool_code_shared_helper` asserts the message mentions the
   offending construct, so keep messages descriptive.

2. Keep the function signature `-> tuple[bool, str]` and the module-level
   `validate_tool_code(code)` helper unchanged. All existing call sites stay.

3. Do **not** attempt subprocess isolation in this task — it is a larger
   change tracked separately. If you think it is warranted, say so in the
   report; do not implement it here.

### Acceptance criteria
- `validate_code_safety` is AST-based; no `code.lower()` substring matching
  remains.
- New tests in `services/tests/test_tool_sandbox_security.py`:
  - Each of these is rejected with a specific message:
    `().__class__.__mro__[1].__subclasses__()`,
    `getattr(x, "__globals__")`,
    `import os`,
    `from sys import modules`,
    `__builtins__["ev"+"al"]("1")`,
    `breakpoint()`.
  - A benign tool passes:
    ```python
    from langchain_core.tools import tool

    @tool
    def add(a: int, b: int) -> int:
        """Add two numbers."""
        return a + b
    ```
    (adjust the decorator import to whatever the codebase's example tools use —
    check existing fixtures in the test file).
  - A tool containing the literal string `"open(the file)"` inside a
    docstring/return value (not a call) is **not** rejected for that reason.
- All previously-passing assertions in `test_tool_sandbox_security.py` still
  pass.
- These tests run (not skip) in the lean venv — see Task 5.

---

## 5. Task 3 — #2034: LNA CORS — UI warning + regression test

**Severity: Medium.** The dangerous header is already gone; finish the issue.

### Already done — do NOT redo
`src/airunner/components/server/local_http_server.py`:
- `_lna_allowed_origin()` returns the request `Origin` **only** when it is a
  loopback origin (`127.0.0.1` / `localhost` / `[::1]`), else `None`.
- `_send_lna_cors_headers()` emits `Access-Control-Allow-Origin: <that origin>`
  or nothing — never `*`. `Access-Control-Allow-Private-Network: true` kept.

### Residual problem
Issue acceptance criterion 2: *"UI shows a warning when LNA is enabled."*
Currently only a tooltip exists on the checkbox
(`src/airunner/components/settings/gui/widgets/service_settings_widget.py:117`).
There is no regression test for the CORS behaviour.

### Required changes

1. **Visible UI warning.** In `service_settings_widget.py`, when the LNA
   checkbox is toggled on (and on load if already enabled), show a persistent
   inline warning (a `QLabel` styled as a warning, or the pattern already used
   elsewhere in settings widgets for warnings — search for one). Text, roughly:
   > **Local Network Access is enabled.** Other devices on your network can
   > reach AI Runner's local server. Only enable this on trusted networks.
   Hide it again when unchecked. Mirror an existing warning-label pattern; do
   not add new styling infra.

2. **Regression test.** Extend the existing
   `src/airunner/components/server/tests/test_local_http_server_cors.py`
   (that file already exercises this handler — follow its style; do not create a
   parallel file). Assert:
   - Request with `Origin: https://evil.example` → response has **no**
     `Access-Control-Allow-Origin` header (or it is absent), and never `*`.
   - Request with `Origin: http://127.0.0.1:<port>` → response echoes exactly
     that origin.
   - `Access-Control-Allow-Private-Network: true` is still present when LNA is
     enabled.
   Look at how `local_http_server.py` is currently tested (grep tests for
   `local_http_server` / `LNA` / `_lna`) and follow that style. If it is not
   currently tested at all, construct the handler with a fake request as the
   stdlib `BaseHTTPRequestHandler` tests do.

### Acceptance criteria
- A foreign origin gets no permissive CORS (test proves it).
- Loopback origin still works (test proves it).
- Toggling LNA in the settings widget shows/hides a visible warning (not just a
  tooltip). Note the file+line of the warning widget in the report.
- New test passes in `.venv-ci`.

---

## 6. Task 4 — #2035: verify keyring migration is complete

**Severity: Medium.** Believed fully fixed; this task is *verification + close
any gap*, not a rewrite.

### Already done
- `services/src/airunner_services/database/secret_store.py` — keyring wrapper
  (`store_secret` / `retrieve_secret` / `clear_secret`), plaintext fallback
  when no backend.
- `application_settings.py` / `llm_generator_settings.py` key columns are
  documented as "keyring reference / plaintext fallback".
- Serialization layer moves secrets to the keyring on write and injects them on
  read (`normalized_values` / `serialize_record`).
- Alembic migration exists; `test_secret_storage.py` asserts it calls
  `store_secret(...)` for `hf_api_key_read_key`, `hf_api_key_write_key`,
  `civit_ai_api_key`, `api_key`, and asserts `chmod 600` on the sqlite file.

### Required verification (report each with evidence)
1. Every **read** path that consumes these keys goes through
   `retrieve_secret` (or the serialization layer), including any in
   `src/airunner` (GUI). Grep for `hf_api_key_read_key`, `civit_ai_api_key`,
   `hf_api_key_write_key`, and `.api_key` usages; list each consumer and
   confirm none reads the raw column expecting a live secret.
2. The migration actually **clears** the plaintext column after moving it
   (sets it to `""` / the reference), not just copies it. Quote the migration.
3. `keyring` is an **optional** import everywhere (no hard dependency added to
   `install_requires`). Confirm.
4. Headless path: `test_plaintext_fallback_when_keyring_missing` covers it —
   confirm it still passes.

### If a gap is found
Fix only that gap (e.g. a GUI read that bypasses `retrieve_secret`), add a
test, and note it. If no gap: state "no code change; #2035 acceptance criteria
met" with the evidence table.

### Acceptance criteria
- Report contains a consumer table for all four key fields.
- `test_secret_storage.py` passes in `.venv-ci` (it already does — keep it
  green).
- Any newly found gap has a fix + test.

---

## 7. Task 5 — SEC tests must run in CI (coverage gap)

**Why:** in the lean `.venv-ci` / `Hybrid Runtime CI` install,
`test_model_load_security.py` and `test_tool_sandbox_security.py` currently
report `skipped` (module-level `pytest.importorskip` on the melo TTS vendor /
the langgraph agent stack). So the security regressions these files guard are
**not enforced in CI**. `test_secret_storage.py` does run.

### Required changes

1. **Split, don't lower the bar.** For each of the two files, separate the
   assertions that need heavy deps from the ones that do not:
   - Source-scan / behavioural assertions that only need `ast`, `pathlib`,
     `importlib`, or importing the *validator* module in isolation → must run
     in the lean env.
   - Assertions that truly need `torch` / `transformers` / `langgraph` → keep
     an `importorskip` guard scoped to just those tests (not the whole module),
     e.g. move them into a class or use a local `importorskip` inside the test.
   Concretely: `test_all_torch_load_calls_use_weights_only`,
   `test_no_bare_pickle_load_in_language_base`,
   `test_trust_remote_code_disabled_by_default`,
   `test_safe_g2p_cache_*` (the `_SafeG2PUnpickler` is pure-Python — import it
   directly without importing `melo.api`) → lean-env runnable.
   The Task 1 and Task 2 tests must be lean-env runnable by construction.

2. **Wire into the CI job.** `.github/workflows/eval-tests.yml`,
   `runtime-contract-tests` job — add to the explicit `pytest` file list:
   ```
   services/tests/test_model_load_security.py
   services/tests/test_tool_sandbox_security.py
   services/tests/test_secret_storage.py
   ```
   (Keep the existing entries.) The job installs only `[development]`, so the
   lean-runnable split from step 1 is what makes this pass.

3. Verify: in `.venv-ci`,
   ```
   .venv-ci/bin/python -m pytest services/tests/test_model_load_security.py \
     services/tests/test_tool_sandbox_security.py services/tests/test_secret_storage.py -q
   ```
   reports **0 skipped** for the security-critical assertions (a couple of
   genuinely torch-only tests may still skip — list them explicitly in the
   report and justify).

### Acceptance criteria
- The three test files are in the `runtime-contract-tests` file list.
- The Task 1 / Task 2 / Task 3 tests execute (not skip) in `.venv-ci`.
- No security assertion was deleted or weakened to achieve this — only
  re-scoped. The report shows a before/after of which tests run in the lean env.

---

## 8. Task 6 — #2057 & Task 7 — #2048

### Task 6 — #2057: `setuptools` vs `torch` constraint

`shared/airunner_common/package_metadata.py` pins `torch==2.13.0+cu129`, whose
runtime metadata requires `setuptools<82`. `pyproject.toml` build-system uses
`setuptools>=80.9.0`; open PR **#2022** wants `>=84.0.0`. Bumping past 82
breaks `pip check`.

**Changes:**
- Pin `setuptools>=80.9.0,<82` in all three build-system files that carry it:
  `pyproject.toml:2`, `services/pyproject.toml:6`, `native/pyproject.toml:6`
  (re-grep `requires = \["setuptools` to confirm none were added).
- If `DEVELOPMENT_REQUIREMENTS` or any extra pins `setuptools`, align it to
  `>=80.9.0,<82`.
- Add a test `services/tests/test_dependency_constraints.py` (or extend
  `test_third_party_notices.py`'s neighbour) that asserts no packaging file
  requests `setuptools>=82` while `torch` is pinned `<2.14` — a simple source
  scan is fine.
- In the report, recommend closing PR #2022 (or rebasing it to `<82`); do not
  touch the PR yourself.

**Acceptance:** `.venv-ci/bin/pip check` is clean for the `setuptools`/`torch`
pair (note: other pre-existing `pip check` noise unrelated to setuptools is out
of scope — list it, don't fix it).

### Task 7 — #2048: drift guard for duplicated modules

Four modules exist in both `src/airunner/` (GUI) and
`services/src/airunner_services/` (services):

| Module | GUI path | Services path | Current diff |
|--------|----------|---------------|--------------|
| `file_policy` | `src/airunner/runtimes/file_policy.py` | `services/src/airunner_services/runtimes/file_policy.py` | **identical** |
| `daemon_config` | `src/airunner/runtimes/daemon_config.py` | `services/src/airunner_services/runtimes/daemon_config.py` | **4 lines drifted** |
| `url_safety` | `src/airunner/url_safety.py` | `services/src/airunner_services/url_safety.py` | **57 lines drifted** |
| `runtime_layout` | `src/airunner/runtime_layout.py` **and** `src/airunner/runtimes/runtime_layout.py` | `services/src/airunner_services/config/runtime_layout.py` | multiple copies |

`url_safety` is security-relevant (SSRF/allowlist — see commit
`23bc2e114`). A silent drift there is the actual risk in #2048.

**Approach (pick the lighter one that fits the codebase):**

- **Preferred:** make the **services** copy canonical and replace the GUI copy
  with a thin re-export:
  ```python
  # src/airunner/url_safety.py
  from airunner_services.url_safety import *  # noqa: F401,F403
  from airunner_services.url_safety import <explicit names…>
  ```
  Only do this where `src/airunner` already imports `airunner_services` freely
  (it does for many things). **Do not** create a new import cycle — if the GUI
  must work without `airunner_services` importable, fall back to the drift-guard
  test instead for that module.
- **Fallback (always acceptable):** keep both files but add
  `services/tests/test_module_drift_guard.py` that reads both files and asserts
  they are byte-identical (after stripping a permitted header comment). Before
  the assertion can pass you must **reconcile the current drift**: diff each
  pair, determine which side is correct (for `url_safety`, the side with the
  more complete SSRF blocklist — likely `services`), and copy it over. Document
  each reconciliation in the report (what differed, which side won, why).

**Acceptance criteria:**
- Either the GUI modules are re-export shims, or a drift-guard test exists that
  would fail on any future divergence.
- The three currently-drifted pairs are reconciled; the report explains each.
- `url_safety` behaviour is unchanged or strictly safer (never loosened). Run
  `services/tests/test_download_security.py` and any `url_safety` test — all
  green in `.venv-ci`.
- No import cycles introduced (`.venv-ci/bin/python -c "import airunner"` and
  `-c "import airunner_services"` both succeed).

---

## 9. Report format (what you hand back)

Produce `SECURITY_FIXES_REPORT.md` at the repo root with:

1. **Branch & commits** — branch name, `git log --oneline master..HEAD`.
2. **Per task (1–7):**
   - Status: `DONE` / `NO CHANGE NEEDED` / `PARTIAL` (+ why).
   - Files changed (path — one-line what).
   - Acceptance criteria: quote each bullet from this plan and mark ✅/❌ with
     evidence (command output, file+line).
   - New tests: names + what they prove.
3. **Test evidence** — paste the full output of, run in `.venv-ci`:
   ```
   .venv-ci/bin/python -m pytest \
     services/tests/test_model_load_security.py \
     services/tests/test_tool_sandbox_security.py \
     services/tests/test_secret_storage.py \
     services/tests/test_download_security.py \
     services/tests/test_dependency_constraints.py \
     src/airunner/components/server/tests/test_local_http_server_cors.py \
     -q
   ```
   (add `test_dependency_constraints.py` only if you created it under that
   name; otherwise name the file you used.)
   plus `.venv-ci/bin/pip check` output, plus
   `.venv-ci/bin/python -c "import airunner; import airunner_services; print('ok')"`.
4. **Issues now closeable** — list of #s with the one line of evidence each.
5. **Deferred / out of scope** — anything you chose not to do and why
   (e.g. subprocess isolation for #2032).
6. **Risk notes** — anything a reviewer should look at hard.

Do **not** claim an acceptance bullet is met without pasted evidence.

---

## 10. Definition of done (all must hold)

- [ ] Tasks 1–7 each `DONE` or `NO CHANGE NEEDED` with evidence.
- [ ] `.venv-ci` full run of the test list in §9.3 — all pass, and the
      security assertions from Tasks 1–3 are **not** skipped.
- [ ] `.venv-ci/bin/pip check` — no `setuptools`/`torch` conflict.
- [ ] `import airunner` and `import airunner_services` both succeed.
- [ ] `git diff master..HEAD` touches only files named in this plan (+ new test
      files + `SECURITY_FIXES_REPORT.md`).
- [ ] No new runtime dependency in `install_requires` (keyring stays optional).
- [ ] Report (`SECURITY_FIXES_REPORT.md`) complete per §9.
