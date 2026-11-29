# CodeQL Alert Triage — 2026-08-29

Repo: `Capsize-Games/airunner` (checked out at `/home/joe/Projects/airunnerdesktop`, branch `master`)
Scope: all 48 open GitHub code-scanning (CodeQL) alerts.
Method: fetched each alert via the REST API, read the flagged file in the working tree,
traced the data flow from source to sink, then either opened a tracking issue (RELEVANT)
or dismissed via the API (NOT RELEVANT). No code was changed.

## Summary

- **3 issues opened** (tracking fixes for 10 alerts):
  - [#2078](https://github.com/Capsize-Games/airunner/issues/2078) — `py/path-injection` in `api/routes/vram.py` (alerts 141, 142, 143, 144)
  - [#2079](https://github.com/Capsize-Games/airunner/issues/2079) — `py/stack-trace-exposure` in legacy/native compat + setup routes (alerts 100, 101, 221, 222, 223)
  - [#2080](https://github.com/Capsize-Games/airunner/issues/2080) — `py/polynomial-redos` in `api/routes/legacy_ollama_compat.py` (alert 224)
- **38 alerts dismissed**:
  - 30 × `false positive`
  - 7 × `won't fix`
  - 1 × `used in tests`
  - (5 path-injection FP dismissals, 4 clear-text-logging FP dismissals, 1 http-response-splitting FP, 2 JS FP dismissals, 18 overly-large-range FP dismissals, 2 JS won't-fix, 5 overly-large-range won't-fix (vendored), 2 clear-text-storage won't-fix, 1 test)
- 10 alerts left **open** (tracked by the 3 issues above).

## Decision table

| Alert | Rule | Path:line | Decision | Issue # / dismissal reason | Rationale (one line) |
|------:|------|-----------|----------|---------------------------|----------------------|
| 67 | py/overly-large-range | src/airunner/components/llm/utils/text_preprocessing.py:63 | Dismissed | false positive | Intentional emoji/symbol Unicode sweep in `strip_emoji_characters`; not a security boundary. |
| 68 | py/overly-large-range | src/airunner/components/llm/utils/text_preprocessing.py:63 | Dismissed | false positive | Same intentional emoji sweep. |
| 69 | py/overly-large-range | src/airunner/components/llm/utils/text_preprocessing.py:63 | Dismissed | false positive | Same intentional emoji sweep. |
| 70 | py/overly-large-range | src/airunner/components/llm/utils/text_preprocessing.py:63 | Dismissed | false positive | Same intentional emoji sweep. |
| 71 | py/overly-large-range | src/airunner/components/llm/utils/text_preprocessing.py:63 | Dismissed | false positive | Same intentional emoji sweep. |
| 72 | py/overly-large-range | src/airunner/components/llm/utils/text_preprocessing.py:63 | Dismissed | false positive | Same intentional emoji sweep. |
| 73 | py/overly-large-range | src/airunner/components/llm/utils/text_preprocessing.py:63 | Dismissed | false positive | Same intentional emoji sweep. |
| 74 | py/overly-large-range | src/airunner/components/llm/utils/text_preprocessing.py:63 | Dismissed | false positive | Same intentional emoji sweep. |
| 75 | py/overly-large-range | src/airunner/components/llm/utils/text_preprocessing.py:64 | Dismissed | false positive | Same intentional emoji sweep. |
| 78 | py/path-injection | src/airunner/components/server/local_http_server.py:389 | Dismissed | false positive | `os.path.commonpath` root-confinement + normpath + `..` rejection before the `os.path.exists()` sink (L360-388). |
| 80 | py/path-injection | src/airunner/components/server/local_http_server.py:527 | Dismissed | false positive | `translate_path` normalizes, rejects absolute/`..`, and enforces `commonpath` vs configured roots before `exists()`. |
| 100 | py/stack-trace-exposure | services/src/airunner_services/api/routes/legacy_llm_stream_payloads.py:40 | **RELEVANT** | [#2079](https://github.com/Capsize-Games/airunner/issues/2079) | `str(exc)` flows into `error_payload` → HTTP NDJSON stream (via `legacy_llm_stream.py:94`). |
| 101 | py/stack-trace-exposure | services/src/airunner_services/api/routes/setup.py:187 | **RELEVANT** | [#2079](https://github.com/Capsize-Games/airunner/issues/2079) | `{exc}` embedded in SSE stream messages (L180). |
| 102 | py/clear-text-storage-sensitive-data | services/src/airunner_services/bin/airunner_civitai_download.py:256 | Dismissed | won't fix | `f.write(chunk)` writes downloaded model bytes; the API key goes to request header/URL, never to stored bytes. Not a secret at rest. |
| 104 | py/incomplete-url-substring-sanitization | services/tests/eval/test_agent_tool_eval.py:169 | Dismissed | used in tests | Test/eval assertion checking for `example.com` substring in agent output; no production impact. |
| 105 | py/overly-large-range | services/src/airunner_services/vendor/melo/text/korean.py:26 | Dismissed | won't fix | Vendored third-party MeloTTS Korean CJK sweep; not maintained here, intentionally strips CJK ideographs. |
| 106 | py/overly-large-range | services/src/airunner_services/vendor/melo/text/korean.py:26 | Dismissed | won't fix | Same vendored CJK sweep. |
| 107 | py/overly-large-range | services/src/airunner_services/vendor/melo/text/korean.py:26 | Dismissed | won't fix | Same vendored CJK sweep. |
| 108 | py/overly-large-range | services/src/airunner_services/utils/text/tts_preprocessing.py:39 | Dismissed | false positive | Intentional emoji sweep in TTS text prep. |
| 109 | py/overly-large-range | services/src/airunner_services/utils/text/tts_preprocessing.py:39 | Dismissed | false positive | Same. |
| 110 | py/overly-large-range | services/src/airunner_services/utils/text/tts_preprocessing.py:39 | Dismissed | false positive | Same. |
| 111 | py/overly-large-range | services/src/airunner_services/utils/text/tts_preprocessing.py:39 | Dismissed | false positive | Same. |
| 112 | py/overly-large-range | services/src/airunner_services/utils/text/tts_preprocessing.py:39 | Dismissed | false positive | Same. |
| 113 | py/overly-large-range | services/src/airunner_services/utils/text/tts_preprocessing.py:39 | Dismissed | false positive | Same. |
| 114 | py/overly-large-range | services/src/airunner_services/utils/text/tts_preprocessing.py:39 | Dismissed | false positive | Same. |
| 115 | py/overly-large-range | services/src/airunner_services/utils/text/tts_preprocessing.py:40 | Dismissed | false positive | Same. |
| 116 | py/overly-large-range | services/src/airunner_services/utils/text/tts_preprocessing.py:40 | Dismissed | false positive | Same. |
| 119 | py/path-injection | services/src/airunner_services/runtimes/file_policy.py:35 | Dismissed | false positive | `normalize_local_path` is itself the sanitizer (strip, reject NUL/URI, expand+resolve); callers pass `allowed_roots` for confinement. |
| 141 | py/path-injection | services/src/airunner_services/api/routes/vram.py:41 | **RELEVANT** | [#2078](https://github.com/Capsize-Games/airunner/issues/2078) | `model_path` query param → `Path().stat()` with no root confinement / basename check. |
| 142 | py/path-injection | services/src/airunner_services/api/routes/vram.py:64 | **RELEVANT** | [#2078](https://github.com/Capsize-Games/airunner/issues/2078) | `Path(model_path)/config.json` opened with no validation. |
| 143 | py/path-injection | services/src/airunner_services/api/routes/vram.py:67 | **RELEVANT** | [#2078](https://github.com/Capsize-Games/airunner/issues/2078) | `open(config_path)` reads arbitrary `config.json`. |
| 144 | py/path-injection | services/src/airunner_services/api/routes/vram.py:92 | **RELEVANT** | [#2078](https://github.com/Capsize-Games/airunner/issues/2078) | `safe_open` on arbitrary `.safetensors` path. |
| 214 | js/redos | src/airunner/components/chat/gui/static/js/conversation.js:235 | Dismissed | false positive | Empirically <0.2ms at 11KB; regex only on sanitized bounded chat HTML in local QWebEngine widget. |
| 215 | js/incomplete-sanitization | src/airunner/components/chat/gui/static/js/conversation.js:830 | Dismissed | false positive | `requestId` is a server-generated UUID (`str(uuid4())`), not attacker-controlled; `CSS.escape` preferred. |
| 218 | js/incomplete-sanitization | src/airunner/components/chat/gui/static/js/conversation.js:17 | Dismissed | won't fix | Backslash not escaped in CSS.escape fallback, but input is a server UUID (hex-only); low-risk local widget. |
| 219 | js/incomplete-sanitization | src/airunner/components/chat/gui/static/js/conversation.js:650 | Dismissed | won't fix | Same UUID-only selector fallback; content itself goes through `escapeHtml`/`sanitizeContent`. |
| 220 | py/clear-text-storage-sensitive-data | services/src/airunner_services/downloads/civitai.py:183 | Dismissed | won't fix | `handle.write(chunk)` stores downloaded model bytes; api_key travels in headers/URL, not into stored bytes. |
| 221 | py/stack-trace-exposure | services/src/airunner_services/api/routes/legacy_native_compat.py:104 | **RELEVANT** | [#2079](https://github.com/Capsize-Games/airunner/issues/2079) | `str(error)` from batch failures serialized into JSON response (L131). |
| 222 | py/stack-trace-exposure | services/src/airunner_services/api/routes/legacy_ollama_compat.py:464 | **RELEVANT** | [#2079](https://github.com/Capsize-Games/airunner/issues/2079) | `str(exc)` → NDJSON stream error payload (L533). |
| 223 | py/stack-trace-exposure | services/src/airunner_services/api/routes/legacy_ollama_compat.py:650 | **RELEVANT** | [#2079](https://github.com/Capsize-Games/airunner/issues/2079) | `str(exc)` → NDJSON generate stream (L683). |
| 224 | py/polynomial-redos | services/src/airunner_services/api/routes/legacy_ollama_compat.py:90 | **RELEVANT** | [#2080](https://github.com/Capsize-Games/airunner/issues/2080) | `re.search(r"(\d+\.?\d*)b", ...)` runs on attacker-controlled `model_name` from `/api/show`; low severity but trivially hardenable. |
| 225 | py/clear-text-logging-sensitive-data | services/src/airunner_services/database/secret_store.py:70 | Dismissed | false positive | Logs only `column_key` (stable identifier), never the secret value. |
| 226 | py/clear-text-logging-sensitive-data | services/src/airunner_services/database/secret_store.py:79 | Dismissed | false positive | Logs `column_key` + keyring exception; secret value never logged. |
| 227 | py/clear-text-logging-sensitive-data | services/src/airunner_services/database/secret_store.py:99 | Dismissed | false positive | Same — only key name + exception. |
| 228 | py/clear-text-logging-sensitive-data | services/src/airunner_services/database/secret_store.py:106 | Dismissed | false positive | Logs `column_key` only; credential value never printed. |
| 230 | py/http-response-splitting | src/airunner/components/server/local_http_server.py:123 | Dismissed | false positive | Empirically verified Python 3.13 `http.server` truncates CRLF at header parse; origin also loopback-allowlisted. |
| 231 | py/path-injection | services/src/airunner_services/downloads/job_service.py:805 | Dismissed | false positive | Sink is inside `_resolve_safe_output_dir` which enforces `relative_to(_download_root())`; all sinks route through it. |
| 232 | py/path-injection | services/src/airunner_services/downloads/job_service.py:827 | Dismissed | false positive | Sink inside `_resolve_safe_file_path` (NUL/basename checks + `_path_within_any_root`); containment re-asserted pre-write (L599). |

## Notes on borderline decisions

- **#224 (polynomial-redos)**: the regex is small and non-nested, so worst-case cost is
  bounded and the practical DoS impact on a localhost daemon is low. Kept as a tracking
  issue because the input is fully attacker-controlled (`/api/show` body) and the fix is
  trivial — consistent with "when genuinely uncertain, treat as real".
- **#230 (http-response-splitting)**: CodeQL flags the `Origin`-echoing header. Two
  independent mitigations were verified: (1) `_lna_allowed_origin` only echoes origins
  whose parsed host is `127.0.0.1`/`localhost`/`::1`, and (2) a live test against
  Python 3.13.5 confirmed that an `Origin` containing `\r\n` is truncated by the header
  parser before it reaches `send_header` (the injected header never appears in the
  response). Dismissed as false positive.
- **JS alerts (214/215/218/219)**: all in the local QWebEngine chat widget. The
  `requestId` values interpolated into selectors are server-generated UUIDs
  (`str(uuid4())` in `chat_prompt_widget.py`), the content path always runs through
  `sanitizeContent` (tag/attr allowlist + `isSafeLinkHref`) or `escapeHtml`, and the
  flagged regex was benchmarked at constant time. Dismissed.
- **Clear-text storage (102/220)**: CodeQL flags `handle.write(chunk)` as "stores
  sensitive data (password)" — the data written is the downloaded model file; the API
  key is only used in the request. Dismissed as won't fix (the stored bytes are not
  credentials).

## Verification

- Pre-flight: `🛡️ security` label created; 0 open issues before triage (no duplicates).
- Post-triage: 10 alerts remain open (the RELEVANT set); 38 dismissed.
- Issues opened: [#2078](https://github.com/Capsize-Games/airunner/issues/2078),
  [#2079](https://github.com/Capsize-Games/airunner/issues/2079),
  [#2080](https://github.com/Capsize-Games/airunner/issues/2080).
