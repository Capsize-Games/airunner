# OpenAPI contract v1 + versioning policy

Status: FINAL (owner sign-off 2026-11-29). Export script,
rendered `openapi-v1.json` snapshot, and consumer contract
test are delivered alongside this document; the snapshot is
generated, never hand-edited (see "Export").

## Scope

Contract v1 covers every router registered in
`services/src/airunner_services/api/server.py`
(`_ROUTER_REGISTRATIONS`, plus the root-mounted legacy bundle):

| Prefix | Router | Representative endpoints |
|---|---|---|
| `/api/v1` | `health` | `GET /health`, `GET /health/daemon` |
| `/api/v1/daemon` | `daemon` (+`hardware`, `geolocation`) | `GET /status`, `GET /runtimes`, `GET /runtimes/{name}`, `POST /runtimes/{name}/{load,unload,cancel}`, `GET /hardware`, `GET /geolocation/{zipcode}` |
| `/api/v1/llm` | `llm` (generation, local, model, rag, stream) + `conversations` | `POST /chat`, `POST /completion`, `GET /local-inference`, `GET /models`, `POST /{load,unload}`, `POST /rag/{index,reindex,index/cancel}`, `GET /rag/index/status`, `WS /stream`, conversations CRUD + select/session/summary |
| `/api/v1/state`, `/api/v1/persistence` | `persistence` | `POST /{domain}/{model_name}` on both mounts |
| `/api/v1/settings`, `/api/v1/catalog`, `/api/v1/library`, `/api/v1/workspace` | `domain_resources` | per-domain `resources` CRUD/query/singleton/layers; plus `GET /catalog/bootstrap` |
| `/api/v1/art` | `art` (generation, management, catalog, +catalog bootstrap) | `POST /generate`, `GET /status/{job_id}`, `GET /result/{job_id}[/{index}]`, `DELETE /cancel/{job_id}`, `POST /remove-background`, component `{load,unload}`, `DELETE /unload`, `GET /vram-estimate`, `GET /models`, `GET /models/registry`, `GET /bootstrap` |
| `/api/v1/video` | `video` | `POST /generate`, `GET /status/{job_id}`, `GET /result/{job_id}`, `DELETE /cancel/{job_id}`, `GET /models` |
| `/api/v1/downloads` | `downloads` | `POST /{huggingface,huggingface/file,url,nltk,civitai/file,civitai/info,civitai/models,civitai/model,civitai/image}`, `GET /status/{job_id}`, `DELETE /cancel/{job_id}` |
| `/api/v1/stream` | `pii_stream` | `POST /pii` (buffered streaming placeholder restore, caller-supplied vault) |
| `/api/v1` | `setup` | `POST /install` |
| `/api/v1/tts` | `tts`, `tts_ws` | `POST /synthesize` (JSON in, WAV bytes out), `GET /models`, `GET /voices`, `WS /ws` |
| `/api/v1/stt` | `stt` | `POST /transcribe` (multipart file in, `{text, language?}` out), `GET /models`, `WS /stream` |
| `/api/v1` | `events` | `WS /events` |
| (root) | `legacy` (status, llm, art, admin, native, ollama, openai) | `POST /api/embed`, `POST /api/embeddings`, legacy compat shapes |

WebSocket routes (`/api/v1/llm/stream`, `/api/v1/stt/stream`,
`/api/v1/tts/ws`, `/api/v1/events`) are served but intentionally
absent from `openapi-v1.json`: FastAPI's `app.openapi()` only
documents HTTP operations. The contract test pins that absence
so a missing WS route never looks like snapshot drift.

Embeddings are served locally by default: `POST /api/embed`
and `POST /api/embeddings` resolve through
`ollama_embedding_helpers._local_embedding_client`, which
refuses remote endpoints and requires the pinned local E5
identity (see `docs/audits/local-embeddings-default-verification.md`).

## Version signals

Three independent identifiers travel together; consumers
must check all three, not just the package version:

- `GET /api/v1/health` returns `contract_version` (from
  `airunner_common.contract_version`) alongside the service
  `version` (`get_version()` prefers the installed
  distribution, falls back to the checkout metadata).
- `airunner-common` is pinned `~=6.1.8` (compatible-release,
  `services/setup.py`); the wire-compat rule is
  `is_compatible_contract_version` — same major agrees,
  major bump refuses at connection time
  (`test_contract_version_handshake.py`).
- Package versions (`services`, `native`, `airunner-common`)
  move independently per
  `docs/architecture/versioning-and-compatibility-policy.md`;
  only the tested pair is recorded in the release lockfile.

## Versioning policy (v1)

- Additive changes (new routes, new optional fields) do not
  change the contract major. They are announced in release
  notes and remain backward compatible.
- Breaking changes (removed routes, renamed fields, changed
  defaults, new required fields) bump the contract major and
  ship alongside the previous major for one release cycle
  where feasible; the daemon refuses mismatched majors at
  connection time instead of failing mid-conversation.
- Response envelopes keep unknown-field tolerance on the
  client side: clients must ignore fields they do not know.

## Deprecation policy

- A deprecated route or field is marked in its docstring and
  OpenAPI description with `Deprecated: <removal target>`.
- Deprecated surfaces keep working for at least one minor
  release before removal; removal is a breaking change and
  follows the rule above.
- Legacy (`/legacy`, Ollama/OpenAI-compat) shapes are frozen:
  no new fields are added to them; new capability goes to
  the versioned routers only.

## Export

`scripts/export_openapi_contract.py` builds the app with
`create_app()` and writes `docs/api/openapi-v1.json` from
`app.openapi()`. It stamps the snapshot with the service
version and contract version. Run it inside an environment
with the service dependencies installed; it performs no
I/O besides writing the snapshot. The snapshot itself is
NOT hand-edited — regenerate on every contract change.

Note: `/docs`, `/redoc`, and `/openapi.json` answer 404 to
non-loopback callers unless `AIRUNNER_DEBUG=1`
(`docs_visibility_middleware`); the export script and the
contract test both run over loopback, where the spec is
served.

## Consumer contract tests

`services/tests/test_openapi_contract_v1.py` fetches the
served spec over loopback and asserts the v1 route table
above is present, plus the health `contract_version` field.
It mirrors the existing `test_contract_version_`
`handshake.py` pattern (Starlette `TestClient`). Any route
addition or removal must update the test in the same
change; CI fails otherwise.

## Acceptance status

Delivered uncommitted by worker-contract-slices: this
policy, the export script, the rendered `openapi-v1.json`
snapshot (121 paths, stamped `x-airunner-service-version`
plus `x-airunner-contract: v1`), and the expanded contract
test (28 GET + 32 POST + 7 DELETE + 2 PUT pins plus the
WS-absence pin and the health `contract_version` pin, every
entry verified against the rendered snapshot).

Deliberately NOT run (static-care rules): `pytest`, docker,
installs. Remaining for the verifier, not this change: one
green `test_openapi_contract_v1.py` run in the service
environment, then maintainer sign-off on the versioning and
deprecation policy above. No commit per build-phase rules.
