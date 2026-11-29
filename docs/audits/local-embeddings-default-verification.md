# Local embeddings as verified default — code-path verification

Status: LIVE-VERIFIED 2026-11-29 (overseer GPU-box run, RTX 5080).
Manifest `verify_e5_model_directory` passed (dim=1024,
rev=4dc6d85); production-exact construction
(`local_files_only=True`, `trust_remote_code=False`,
normalized, CUDA, torch 2.13.0+cu129); 3 docs embedded,
query embedded; all widths 1024, all finite; ranking sane
(cheetah passage first at 0.8506). Full receipt on Kanban
card dab796b9. Corpus recall before/after remains a
follow-up; offline-by-construction stands.

## Claim

The default private-data embedding path is fully local:
pinned `intfloat/e5-large` bytes on disk, verified against
a reviewed manifest before use, with remote endpoints
refused by construction. Nothing in the default path
requires network access.

## Default wiring (local unless opted out)

`services/src/airunner_services/llm/managers/agent/mixins/`
`rag_properties_mixin.py`, `embedding` property: when
`AIRUNNER_EMBED_ENDPOINT` is unset (the default), it calls
`_local_embedding()`; only an explicitly set endpoint
selects `_remote_embedding()` (opt-in Ollama, with an
info-level log line naming the endpoint). Local is the
default by code order, not by documentation.

`_local_embedding()` builds the single shared embedder:

- Fixed on-disk path
  `<base_path>/text/models/llm/embedding/intfloat/e5-large`
  — a local filesystem path, never a Hub repo id.
- `verify_e5_model_directory()` must accept the directory
  first: 9 pinned files (size + SHA-256 each), pinned
  revision `4dc6d85`, dim 1024, `e5-query-passage-v1`
  prefixes, normalized outputs. Mismatch raises
  `E5ModelIdentityError` and the loader returns `None`
  (RAG skips gracefully, it never falls back to remote).
- `trust_remote_code=False`, `model_kwargs["device"]`
  selected locally, and `local_files_only=True` on the
  `HuggingFaceEmbeddings` constructor.
- Wrapped as `VerifiedE5Embedder` carrying the verified
  identity plus the runtime activity lock, then cached on
  the manager — one verified instance per process.

## Serving path (API)

`services/src/airunner_services/api/routes/`
`ollama_embedding_helpers.py`:

- `_local_embedding_client()` prefers an injected
  `LocalEmbeddingClient`, else re-verifies the initialized
  E5 (path, identity, fingerprint via `_e5_identity()`).
  A set `AIRUNNER_EMBED_ENDPOINT` makes these routes
  answer unavailable — the local-only routes never proxy
  to a remote endpoint.
- `handle_ollama_embedding()` validates inputs, 404s on
  model mismatch (`model_not_found`), and embeds with
  `client.embed_documents()` for both `/api/embed` and
  `/api/embeddings` (legacy vs current response shapes
  only differ in envelope).
- Async variant runs the same function on the owning LLM
  worker queue (`handle_ollama_embedding_async`), so model
  inference stays ordered with generation.

## Adapter guarantees

`services/src/airunner_services/runtimes/local_embeddings.py`
(`LocalEmbeddingClient`):

- Never loads, downloads, or dials out: the embedder
  arrives injected; construction only type-checks it.
- Refuses remote-shaped embedders fail-closed:
  `_REMOTE_ATTRIBUTES` (`base_url`, `api_base`, `api_key`)
  inspected on the type MRO (never triggering instance
  descriptors), plus class-name markers
  (`ollama`/`openai`/`openrouter`/`remote`).
- Input bounds: non-string rejected, 8 KiB per text,
  256 texts per `embed_documents` batch.
- Every vector is width-checked against the identity
  (1024) and raises
  `ServiceError(embedding_space_mismatch)` on drift;
  non-finite values are rejected.
- `verified_e5_client_for_manager()` re-checks resolved
  path equality AND full identity equality (model id,
  revision `4dc6d85`, dim 1024, manifest fingerprint)
  before wrapping — a substituted model cannot pass.

## Offline evidence (no-network proof)

- `e5_model_identity.py` imports only
  `dataclasses`/`contextlib`/`hashlib`/`json`/`os`/
  `pathlib`/`stat`/`typing` plus the sibling
  `embedding_contracts` module. No socket, HTTP, or
  Hub-download call exists in the file.
- `local_embeddings.py` imports only `math`/`pathlib`/
  `typing` plus the two sibling runtime modules.
- `embedding_contracts.py` is pydantic value shapes only.
- The only module that touches model bytes,
  `rag_properties_mixin._local_embedding()`, does so
  through `local_files_only=True` +
  `trust_remote_code=False` after the manifest check.

## Index + query coverage

- Index: `embed_documents()` (bounded batch, per-vector
  width + finiteness checks, length mismatch guarded by
  the caller in `handle_ollama_embedding`).
- Query: `embed_query()` (same single-text bound and
  width check). Both RAG retrieval and the served API
  share the one verified embedder/identity above.

## Open (needs a live-model run, explicitly not done here)

- No embedding was executed: model weights were not
  loaded and no vector was produced in this task.
- Artifact presence (the 1.3 GB `model.safetensors` at
  the pinned path) was not checked on any machine.
- Retrieval quality over a real corpus (recall before /
  after the E5 switch) still needs the GPU-box run with
  test receipt before any offline or quality claim ships.
