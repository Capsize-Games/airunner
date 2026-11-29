# CodeQL Security Fix Implementation Report — 2026-08-29

This report documents the fixes implemented for the three tracking issues opened
during the CodeQL alert triage (see
[`plans/codeql-alert-triage-2026-08-29.md`](codeql-alert-triage-2026-08-29.md)):
[#2078](https://github.com/Capsize-Games/airunner/issues/2078),
[#2079](https://github.com/Capsize-Games/airunner/issues/2079), and
[#2080](https://github.com/Capsize-Games/airunner/issues/2080).

All work was done in the `Capsize-Games/airunner` checkout at
`/home/joe/Projects/airunnerdesktop` (branch `master`). No code was pushed;
changes are staged in the working tree.

---

## 1. Issue #2078 — py/path-injection in `api/routes/vram.py` (alerts 141-144)

**File changed:** [`services/src/airunner_services/api/routes/vram.py`](../services/src/airunner_services/api/routes/vram.py)

### Problem
`GET /api/v1/art/vram-estimate?model_path=<anything>` accepted an arbitrary path
and fed it straight into `Path(...).stat()`, `open(config.json)`, and
`safe_open(...)` with no normalization or confinement. An attacker able to reach
the daemon API could read any file on the host by path guessing/iteration.

### Fix
Added `_validate_model_path()` which is applied before any filesystem access:

- Rejects non-string, empty, NUL-containing, and relative (`..`) values.
- Normalizes via `expandvars` + `expanduser` + `resolve()` (collapses `..` and
  symlinks) and requires an absolute result.
- **Single model file** (`.safetensors`, `.pt`, `.bin`, `.pth`, `.ckpt`, `.gguf`)
  is allowed **anywhere** — the GUI lets users point a custom model at a
  `.safetensors` file that has not been imported into the app data folder
  (verified in `stable_diffusion_settings_widget.py`, the browse dialog filters
  to `*.safetensors` and "No" to import keeps the in-place path).
- **Directory** is only allowed **inside** `AIRUNNER_BASE_PATH` (catalog models),
  so `rglob`/`open` can never enumerate arbitrary host directories.
- Rejects everything else with `400 model_path is not valid`.

The endpoint now returns the validated (resolved) path in the response.

### Verification
- `py_compile` passes.
- End-to-end via `TestClient`:
  - custom `.safetensors` file anywhere → `200`
  - model directory under `AIRUNNER_BASE_PATH` → `200`
  - `/etc/passwd` → `400`
  - non-model file (`notes.txt`) → `400`
  - directory outside `AIRUNNER_BASE_PATH` → `400`
  - traversal / relative / empty values → rejected
- `art.py` still lazily imports the router; `/vram-estimate` registered.

---

## 2. Issue #2079 — py/stack-trace-exposure in legacy/native compat + setup (alerts 100, 101, 221-223)

**Files changed:**
- [`legacy_llm_stream_payloads.py`](../services/src/airunner_services/api/routes/legacy_llm_stream_payloads.py) — documented that `error_payload`'s `message` must be generic (no `str(exc)`).
- [`legacy_llm_stream.py`](../services/src/airunner_services/api/routes/legacy_llm_stream.py) — `error_payload("Error invoking LLM")` (was `f"...: {exc}"`); exception already logged via `logger.exception`.
- [`setup.py`](../services/src/airunner_services/api/routes/setup.py) — SSE message `Failed: {repo_id}` (was `Failed: {repo_id} — {exc}`); exception still logged.
- [`legacy_native_compat.py`](../services/src/airunner_services/api/routes/legacy_native_compat.py) — batch item `"error": "Request failed"` (was `str(error)`); exception now logged via `logger.warning`.
- [`legacy_ollama_compat.py`](../services/src/airunner_services/api/routes/legacy_ollama_compat.py) — streaming and non-streaming chat/generate error payloads now use the generic `"Failed to generate response"` (stream) / `HTTPException(500, "Failed to generate response")` (non-stream); exceptions logged with `exc_info=True`.
- [`legacy_llm_nonstream.py`](../services/src/airunner_services/api/routes/legacy_llm_nonstream.py) — added module logger; `HTTPException(500, "Request failed")` with `logger.error(..., exc_info=True)`.
- [`legacy_openai_compat.py`](../services/src/airunner_services/api/routes/legacy_openai_compat.py) — stream `{"error": {"message": "Request failed"}}` and non-stream `HTTPException(500, "Request failed")`; exceptions logged with `exc_info=True`.
- [`llm_stream_routes.py`](../services/src/airunner_services/api/routes/llm_stream_routes.py) — WebSocket `"content": "Server error"` (was `f"Server error: {str(exc)}"`); logged with `exc_info=True`.
- [`llm_model_routes.py`](../services/src/airunner_services/api/routes/llm_model_routes.py) — `detail="Error listing models"` (was `f"... {str(exc)}"`); logged with `exc_info=True`.

### Problem
`str(exc)` from model-loading/LLM-invocation/batch failures was serialized into
HTTP/SSE/NDJSON/WebSocket responses, leaking internal paths and environment
details to the client.

### Fix
Every flagged sink now returns a **generic, stable** message to the client while
the full exception (with `exc_info=True`) stays in the server-side log. The
`downloads.py` `str(exc)` sites were reviewed and left untouched: they are
`ValueError` re-raises carrying intentional client-facing validation messages
(e.g. "download output directory must be inside X"), not stack traces.

### Verification
- All modified files `py_compile`.
- `test_legacy_api_surface.py` (5 tests) passes — the Ollama/OpenAI/native
  surface still answers correctly.
- `test_loopback_auth.py`, `test_tool_sandbox_security.py`, `test_model_load_security.py`,
  `test_secret_storage.py`, `test_download_security.py` (105 tests total) pass.

---

## 3. Issue #2080 — py/polynomial-redos in `legacy_ollama_compat.py:90` (alert 224)

**File changed:** [`services/src/airunner_services/api/routes/legacy_ollama_compat.py`](../services/src/airunner_services/api/routes/legacy_ollama_compat.py)

### Problem
`re.search(r"(\d+\.?\d*)b", name_lower)` ran on the attacker-controlled
`model_name` from `POST /api/show` — a polynomial-ReDoS surface.

### Fix
Replaced the regex in `parameter_size_from_name()` with a **single-pass, linear
scan** that accumulates `<digits>[.<digits>]` and returns the token immediately
followed by `b`. Removed the now-unused `import re`.

### Verification
- Behavior parity on 15 representative model names (`qwen2.5b`, `llama-3.2-3b`,
  `mistral-7b`, `phi-1.5b`, `airunner:latest`, `gpt4o`, `8b`, `0.5b`, `7b-v3`,
  `12b`, `70b`, `34b`, `1.5b-instruct`, `qwen3:32b`, `xx-0b0b-0.0b`) — all
  match the old regex output.
- `metadata_from_name('qwen2.5b')` still returns `parameter_size == "2.5B"`.
- No remaining `re.` usage in the module.

---

## Files changed (10)

```
services/src/airunner_services/api/routes/vram.py                (+_validate_model_path, HTTPException 400)
services/src/airunner_services/api/routes/legacy_ollama_compat.py (linear scan, generic errors, drop re import)
services/src/airunner_services/api/routes/legacy_llm_stream_payloads.py (docstring contract)
services/src/airunner_services/api/routes/legacy_llm_stream.py   (generic error message)
services/src/airunner_services/api/routes/legacy_llm_nonstream.py (logger + generic detail)
services/src/airunner_services/api/routes/legacy_openai_compat.py (generic stream + non-stream errors)
services/src/airunner_services/api/routes/legacy_native_compat.py (batch error generic + log)
services/src/airunner_services/api/routes/llm_stream_routes.py   (WebSocket generic error)
services/src/airunner_services/api/routes/llm_model_routes.py    (generic list-models error)
services/src/airunner_services/api/routes/setup.py               (SSE generic failure message)
```

## Test summary

| Suite | Result |
|---|---|
| `test_legacy_api_surface.py` | 5 passed |
| `test_secret_storage.py` + `test_download_security.py` | 60 passed |
| `test_loopback_auth.py` + `test_tool_sandbox_security.py` + `test_model_load_security.py` | 105 passed (combined) |
| `py_compile` on all 10 modified files | pass |
| `_validate_model_path` unit checks (9 cases) | pass |
| `parameter_size_from_name` parity (15 cases) | pass |
| End-to-end VRAM endpoint (5 cases) | pass |

Pre-existing collection errors in `test_complexity_report_parity.py`,
`test_third_party_notices.py`, and `test_llm_generate_worker_idle_unload.py`
were confirmed identical at HEAD (unrelated to these changes).

## Notes
- The GUI-local `Error invoking LLM: {exc}` in `src/airunner/components/llm/api/llm_services.py:510`
  was reviewed and left as-is: it is a local Qt signal displayed to the local
  user, not an HTTP response — not a remote stack-trace exposure.
- Black reports the touched files as "would reformat", but unmodified files at
  HEAD fail the same check (project config is `line-length = 79` while the tree
  is formatted at ~88), so no reformat pass was run to avoid unrelated churn.
