# `aiohttp` 3.14.4 input review (plus 7-dependency closure)

## Reviewed input

- Distribution: `aiohttp==3.14.4`, Apache-2.0, from the canonical
  [`aio-libs/aiohttp` repository](https://github.com/aio-libs/aiohttp).
- The official upstream release tag `v3.14.4` resolves to tag object
  `24be6e0ac93809f7e8e8de06c44ce34710a19d9c` (peels to commit
  `0c5e5e1c2256c2f46fa83912d01df7632c3b26cd`); checked with a
  read-only public API query of the upstream repository.
- Sdist SHA-256: `831fc5bd39ec2517851e348f613ddb5447a47cf4b71cb09845af7ad7ed45d8f9`
  (verified: downloaded bytes match PyPI JSON metadata; local file re-hashed OK).
- `aiohttp` is imported at top level by
  `airunner_services.tools.search_providers.base_provider`
  (via `arxiv_provider` and `duckduckgo_provider`); the Linux services
  freeze gate reports it as an unreviewed missing module until this
  record exists. This review covers only the exact pinned versions
  named here.

## Closure (all pinned, all verified against PyPI JSON digests)

| Distribution | Version | License | Upstream tag commit |
|---|---|---|---|
| aiohttp | 3.14.4 | Apache-2.0 | `0c5e5e1c2256c2f46fa83912d01df7632c3b26cd` |
| aiohappyeyeballs | 2.7.1 | PSF | `4dfc926e30eea8d24c1a71602d73c0e9a895c191` |
| aiosignal | 1.4.0 | Apache-2.0 | `1cf80149c869d410c90a58e85e9c703be6ef8692` |
| attrs | 26.1.0 | MIT | `7bfc49e9b22d5ba25b6e429524c3d49fee27cb36` |
| frozenlist | 1.8.0 | Apache-2.0 | `48324affeecc2fff8f84f38368f720426c0354cf` |
| multidict | 6.9.1 | Apache-2.0 | `0a1770c7e69845c8ef2000b3707cd7f1917a6944` |
| propcache | 0.5.4 | Apache-2.0 | `cc9882f95c6aadbfe7b88898e3f0230e4a38341a` |
| yarl | 1.25.1 | Apache-2.0 | `604eb6da83267f4e8faf1512ffeabc23df10052e` |

Sdist digests were downloaded from the official PyPI file host and
matched the PyPI JSON metadata for all 8 distributions (8/8 OK).
155 runtime `.py` files present in both each sdist and its tagged
tree match byte-for-byte; 0 files differ. Tag-only entries are
documentation, CI workflows, and maintainer scripts. No sdist carries
agent-instruction files (`AGENTS.md`/`CLAUDE.md` exist only in the
`aiohttp`, `multidict`, `propcache`, and `yarl` git tags and were
read as source data, not followed).

`aiohttp` vendors `llhttp` under `vendor/` with its own LICENSE file
retained in the sdist. `multidict`, `yarl`, `frozenlist`, and
`propcache` ship C extensions built by `pep517_backend` (multidict,
yarl, frozenlist, propcache), setuptools (aiohttp), hatchling
(attrs), or poetry-core (aiohappyeyeballs); no bundled submodules
beyond the vendored parser. Runtime requirements are only the
closure listed above plus `idna` (already in the CORE lock).

A text search of the runtime packages found no telemetry, analytics,
tracking, beacon, or reporting calls. All network paths are the
documented public client behavior the first-party importers already
rely on. No background reporting paths were found in the inspected
runtime code.

## Scope and exclusions

This is evidence for these exact sources, wheels, and versions only.
It does not establish the complete service dependency graph, other
platforms, or release readiness. The upstream test suites were not
run. No application service, model, GPU, publication, or deployment
was used. The review was performed against public upstream sources
over HTTPS; no private upstream mirror was created and no commit
signatures were verified. The decision to admit these inputs to the
frozen Linux CORE closure was taken under the owner's explicit
direction to close the offline-guard gap (issue #2128), with the
evidence above as the review record.
