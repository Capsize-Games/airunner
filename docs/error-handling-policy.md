# Error-handling policy for `airunner_services` (issue #2485)

## Measurement (2026-11-28 tree)

Counted with `rg '^\s*except\s+Exception\b'` plus an AST pass over
`services/src/airunner_services` (`ast.ExceptHandler` nodes):

- `except Exception` lines: **854** (issue says ~861; drift is tree churn).
  888 handler nodes including `except (Exception, ...)` tuple forms.
- Bare `except:`: **0**.
- Handlers with no logging call and no `raise`: **379**.
- Of those, single-statement `pass` / `return` / `continue` / `break`
  swallows: **288** (issue says ~203; the gap is definitional — see below).

"Silent" here means the handler body contains no logging call
(`log*`, `print`, `emit*`, `traceback`, telemetry) and no `raise`,
counting nested calls. "Log-and-swallow" (405 sites) is usually fine;
"silent" (379) is the burn-down list, starting with the 288 trivial ones.

Reproduce: `rg -c` the pattern above, or re-run the AST classifier used
for this doc (no AI-model, GPU, network, or daemon dependencies).

## Per-layer policy

| Layer | Rule |
|---|---|
| API routes (`api/routes/*`, `api/server.py`) | Never swallow. Convert to an HTTP error response; log with context. A `return None`/`pass` fallback lies to the client. |
| Migrations (`database/alembic/*`, `database/db/*`) | Must propagate. A skipped schema change (e.g. reporting "missing" when inspection actually failed) leaves every install quietly un-migrated. Log, then re-raise. |
| Settings persistence (`daemon_client/*`, `database/models/*`) | Writes are not best-effort: a dropped write must at least log. Reads may return documented defaults, but only swallow `ImportError` (Qt absent); anything else propagates. |
| Startup probes (`get_version`, provider/catalog loaders, runtime flags) | Swallow only the "not present" signal (`PackageNotFoundError`, missing-module `ModuleNotFoundError`). A broken-but-present module must raise so the registry/model list visibly fails instead of silently emptying. |
| Best-effort status reads (lifecycle `_read_*`, `_loaded_model_names`, telemetry samplers) | Swallow-with-log is legitimate: the fallback (`None`/`[]`) means "unknown", and the read must never break the operation it observes. Keep the `except` narrow and keep a comment saying why. |
| Background/telemetry threads (`video/telemetry.py`) | Swallow-with-`pass` is legitimate (`# telemetry must never break generation`), but prefer debug logging when a logger exists. |
| Fallback chains (decrypt-with-each-key, format sniffing, QSettings reads) | Returning the documented fallback (`None`/default/next-key) is the contract, not a swallow — but log at debug/warning when the failure is unexpected (DB error, not "row absent"). |

Narrow-est-exception wins everywhere: `except PackageNotFoundError`,
`except ImportError`, `except InvalidToken`, `except (OSError, ...)`.
`except Exception` survives only at documented trust boundaries
(worker loops, route handlers, migration guards) and must log.

## Ground rules (review checklist)

Every `except` in `services/src/airunner_services` must satisfy one of
these, or carry an inline comment naming the case it is in:

1. **Log-and-raise** — the layer propagates, and the log explains the
   context a future reader needs.
2. **Log-and-fallback** — the documented fallback (`None`, `[]`, next
   key, default base path) is the contract; the log distinguishes "not
   present" from "query failed" so the two never look alike.
3. **Reasoned silent pass** — a `#` comment states why silence is safe
   here (telemetry must never break generation; the helper is itself
   best-effort logging and cannot log its own failure).
4. **No bare `except:`** — always `except <Type>` or
   `except Exception`. Bare handlers also swallow `KeyboardInterrupt` /
   `SystemExit`, which nothing in this service is allowed to do.

Logs must not carry user prompts, model output, credentials, or raw API
payloads (see `utils/application/log_hygiene.py`). New handlers are
reviewed against the table above, not against the surrounding file's
habits — the 379 silent sites below are the proof that habit drifts.

## Fixed in this slice (5 sites)

1. `utils/application/get_version.py` — dropped `except Exception:
   continue`; only `PackageNotFoundError` skips to the next package name.
   Unexpected `importlib.metadata` failures now propagate instead of
   silently reporting the checkout fallback.
2. `model_management/model_registry.py::_load_provider_config` — returns
   `None` only when the provider-config module itself is missing
   (`ModuleNotFoundError` naming it or its parents). Real import bugs and
   a missing `LLMProviderConfig` attribute now raise instead of silently
   registering zero LLM models.
3. `database/db/column.py::_table_has_column` — inspection failure is
   logged and re-raised instead of reported as "column missing", which
   used to make `drop_column_by_name` skip with a misleading warning.
4. `preload_settings_store.py::_first_enabled_llm_model` — DB errors now
   log a warning (new `_log_warning` helper, same pattern as
   `_log_info`/`_log_debug`) instead of silently resolving to "no model".
5. `daemon_client/resource_store.py::_set_qsettings_value` — split the
   optional-dependency guard (`except ImportError: return`, mirroring
   `database/models/application_settings.py`) from write failures, which
   now log a warning instead of vanishing. Per-key best-effort behavior
   of `_write_local_values` is unchanged.

Regression tests: `services/tests/test_error_handling_2485.py`.

## Fixed in the next slice (3 sites)

6. `api/routes/art_model_base.py::query_first` — database failures now
   propagate instead of returning `None` ("no settings"). Callers that
   must tolerate a broken settings store (`service_base_path`) catch and
   warning-log the failure, then use the documented default base path.
   `generator_settings_record()` callers now surface DB errors (a 500)
   instead of silently falling back to default version settings.
7. `api/routes/art_model_base.py::service_base_path` — the existing
   fallback for unreadable settings now emits a warning log with
   traceback instead of a bare `pass`.
8. `api/routes/art_generation_job_routes.py::cancel_job` — a failed
   best-effort runtime cancel now warning-logs with traceback; the
   tracker state remains authoritative and the response is unchanged.

Regression tests: the same `test_error_handling_2485.py` (slice-2
section). The global counts above are from the 2026-11-28 measurement;
this slice removes three trivial swallows from the burn-down list.

## Fixed in slice 3 (5 files, 8 handlers)

All are log-and-fallback (nothing propagates that didn't before), in
non-GPU paths only. `llm/`, `art/`, `workers/`, `runtimes/` untouched.

1. `service_manager.py` (Windows handler `is_installed`) — debug-logs
   probe failures (missing `nssm` is the normal non-Windows case) so a
   real failure leaves a trace; still returns `False`.
2. `database/session.py::reset_engine` — debug-logs broken session
   `remove()` / engine `dispose()` teardown; reset still completes.
3. `lifecycle_service.py::_read_llm_worker_status` and
   `_loaded_model_names` — debug-log failures with a "unknown" comment;
   fallbacks (`None`/`[]`) unchanged. `_log_preload_environment` gains a
   reasoned-silent-pass comment (best-effort logging cannot log its own
   failure).
4. `api/routes/art_schedulers.py::stored_scheduler_names` — warning-logs
   DB failures with traceback; the documented `[]` fallback (contract
   enum wins) is unchanged, but a failure no longer looks like an empty
   table.
5. `utils/application/api_reference.py::peek_registered_api` — debug-logs
   registry-lookup failures; `None` fallback unchanged.

Regression tests: `test_error_handling_2485.py` (slice-3 section, 8 new
tests; 25 total). Re-measurement after this slice (HEAD `2b200f45d`,
same AST classifier as the method note below): 848 `Exception`
handlers, 590 silent, 265 trivial — seven trivial swallows removed.
Classifiers differ slightly between slices, so treat the delta as
directional, not exact.

## Fixed in slice 4 (2 files, 5 handlers)

All are log-and-fallback (no propagation change, no behavior change),
in non-GPU paths only. `llm/`, `art/`, `workers/`, `runtimes/` untouched.

1. `daemon_client/gui_bridge_mixin.py::is_connected` — probe failures
   debug-log with traceback (via `getattr(self, "logger", None)` with
   module-logger fallback, as the follow-up below specified); still
   returns `False`.
2. `daemon_client/gui_bridge_mixin.py::_decode_images` — one corrupt
   payload debug-logs with traceback; the batch keeps the other images.
3. `api/loopback_token.py::load_loopback_token` — read errors split:
   `FileNotFoundError` (first run, token not yet created) debug-logs;
   any other `OSError`/`UnicodeDecodeError` warning-logs and refuses
   the token (`None`). Never logs token bytes.
4. `api/loopback_token.py::_has_weak_permissions` — stat failures
   debug-log and still report `False` (the caller just read the file,
   so this is a race/FS fault, not a weak-permissions verdict).
5. `api/loopback_token.py::_tighten_permissions` — chmod/stat failures
   debug-log and still report `False`; the caller already warning-logs
   the refused token, so no double warning.

Regression tests: `test_error_handling_2485.py` (slice-4 section, 8 new
tests; 33 total). Adjacent suites `test_loopback_auth.py` +
`test_release_d03.py`: 32 passed.

## Fixed in slice 5 (DB scope, 6 handlers)

All are log-and-fallback (no propagation change, no behavior change),
in the database/migration scope only (`database/setup_database.py`).
The migration control flow keeps its fail-closed shape: an unreadable
head state still returns `False` so the upgrade path runs instead of
skipping migrations.

1. `_extract_search_path_schema` — an unparseable DB URL debug-logs
   instead of silently meaning "no tenant".
2. `_read_cached_migration_heads` — a missing/corrupt heads cache
   debug-logs instead of silently recomputing.
3. `_database_is_at_head` — a failed head check warning-logs with
   traceback (it triggers the mutating upgrade path) and still
   returns `False`.
4. `_build_alembic_config` — a rejected `version_locations` option
   debug-logs; the default script location still applies.
5. `_run_migration_upgrade` tenant set/reset — tenant-context
   setup/teardown failures debug-log; the upgrade result stands.

Regression tests: `test_error_handling_2485.py` (slice-5 section, 3 new
tests; 36 total). Counts not re-measured in this slice; the delta is
zero silent sites removed by construction (same fallbacks, added logs)
— the win is traceability on the migration path.

## Fixed in slice 6 (legacy status routes, 2 handlers)

Both keep their legacy fallback contracts (same return values, no
propagation change); the win is traceability, same as slice 5.

1. `api/routes/legacy_status_routes.py::current_art_model_status` —
   an unreadable `model_status` probe debug-logs with traceback; the
   `model_is_loaded` flag check below still decides the verdict.
2. `api/routes/legacy_status_routes.py::legacy_llm_models` — a
   failed registry read warning-logs with traceback; legacy clients
   keep the `{"models": []}` contract, but the failure no longer
   looks like a catalog with no models.

Regression tests: `test_error_handling_2485.py` (slice-6 section, 3
new tests; 39 total). Not re-measured; the delta is zero silent
sites removed by construction (same fallbacks, added logs).

## Fixed in slice 7 (API routes, 13 files / 21 handlers)

All remaining unlogged `except Exception:` handlers across
`services/src/airunner_services/api/routes/` now log cleanly (or use
explicit narrowed `KeyError` + logging) while preserving documented
fallback contracts:

1. `legacy_llm_compat.py` — `_loaded_from_lifecycle`,
   `_loaded_from_balancer`, `_loaded_from_worker` debug-log probe errors.
2. `legacy_llm_helpers.py` — `parse_action` narrows to `KeyError` + debug
   log; field-assignment ignores log at debug.
3. `legacy_llm_stream_helpers.py` — `response_usage`,
   `unregister_pending_request`, `is_suppressed_system_message` debug-log.
4. `legacy_art_routes.py` — `_cleanup_signal_handlers` debug-logs.
5. `stt_helpers.py` — invalid base64 frame decode debug-logs.
6. `vram.py` — `config.json` and `safetensors` dtype probes debug-log.
7. `events_handlers.py` — `roster` chatbot lookup warning-logs.
8. `daemon_runtime_health.py` — `configured_llm_metadata` warning-logs.
9. `llm_tool_execution_routes.py` — category/registry fallbacks debug-log.
10. `llm_local_routes.py` — `_configured_model_id` warning-logs.
11. `llm_backfill_routes.py` — `_emit_completed` best-effort signal
    emission debug-logs.
12. `llm_request_registry.py` — observer error and best-effort
    `client.cancel` failure debug-log.
13. `ollama_runtime_metadata.py` — path model-id resolver debug-logs.

Regression tests & route-layer AST guard in
`services/tests/test_error_handling_2485.py` (slice-7 section).

## Enumerated follow-ups (not fixed here)

Remainder of the 285 trivial swallows, grouped for later slices. All
verified by reading only — each needs the same verify-before-change
(read implementation + tests + callers) before fixing:

- `api/routes/*` (~20 remaining trivial sites: `art_schedulers`,
  `legacy_llm_compat`, `legacy_llm_helpers`, `legacy_llm_stream_helpers`,
  `stt_helpers`, `vram`; `legacy_status_routes` fixed in slice 6 above).
  Highest value: these lie to API clients. Convert to HTTP error responses.
- `art/*`, `llm/*`, `workers/*`, `runtimes/*` (majority of the 379).
  Excluded from this slice per the no-GPU/no-network/no-daemon rule;
  many are worker-loop guards that need per-site review against live
  behavior. Do not bulk-fix.
- `daemon_client/gui_bridge_mixin.py:52` (`is_connected` swallows —
  add a debug log; the mixin has no guaranteed logger, so guard with
  `getattr(self, "logger", None)`).
- `model_management/hardware_profiler.py` (documented never-raises GPU
  fact probes — review narrow-ness only, do not add failure modes).
- `database/setup_database.py` swallow sites (`_extract_search_path_schema`,
  `_read_cached_migration_heads`, `_database_is_at_head`,
  `_build_alembic_config`, tenant set/reset) — fixed in slice 5 above
  (log-and-fallback, fail-closed shape kept). Remaining review: whether
  `_database_is_at_head` should propagate instead of forcing the upgrade
  path, per caller.
- Migration scripts with inline `except Exception: pass`
  (`6b36790f3292`, `31194f554323`, `column.safe_alter_column`) — log the
  skipped DDL.
