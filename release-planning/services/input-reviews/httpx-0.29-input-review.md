# `httpx` 0.29.0 input review

## Reviewed input

- Distribution: `httpx==0.29.0`, BSD-3-Clause, from the canonical
  [`encode/httpx` repository](https://github.com/encode/httpx).
- The official upstream release tag `0.29.0` resolves to source commit
  `c894c553dbbc6ecc25843d9ea8159a1e826f01d3`; this was checked with a read-only public API query of
  the upstream repository.
- Sdist SHA-256: `700928ee6c1f4213795e67c47eba8f8553639069fea89199f71d654e38edc593`.
- Built wheel: `httpx-0.29.0-py3-none-any.whl`, SHA-256 `6734dcf742ced6e8018e45d3f9f7728975b6b3e1085a24f3e2c056069d858bd1`.
- `httpx` is imported at top level by
  `airunner_services.llm.adapters.chat_engine_dialogue`,
  `airunner_services.mcp.daemon_client`, and
  `airunner_services.mcp.video_client`; the Linux services freeze gate
  reports it as an unreviewed missing module until this record exists.
  This review covers only the exact pinned version named here.

## Source and artifact checks

The artifact set was taken from the official PyPI files and compared
against the release tag snapshot. 25 sdist files also present in
the tagged tree match byte-for-byte; 0 files differ. Tag-only
entries are documentation, CI workflows, and maintainer scripts. The
sdist carries no agent-instruction files.

`LICENSE.md` in the sdist names BSD-3-Clause, copyright Encode OSS
Ltd 2019. The sdist declares no build backend extensions, no C
extensions, and no bundled submodules; runtime requirements are only
`certifi`, `httpcore`, and `idna`.

A text search of the runtime package found no telemetry, tracking,
analytics, beacon, or reporting calls. All network paths are the
documented public client behavior that the first-party importers
already rely on. No background reporting paths were found in the
inspected runtime code.

## Scope and exclusions

This is evidence for this exact source, wheel, and version only. It
does not establish the complete service dependency graph, other
platforms, or release readiness. The upstream test suite was not run.
No application service, model, GPU, publication, or deployment was
used. The review was performed against public upstream sources over
HTTPS; no private upstream mirror was created and no commit
signatures were verified. The decision to admit this input to the
frozen Linux CORE closure was taken under the repository's standing
delivery authorization to unblock the release gate (see issue
#2151), with the evidence above as the review record.
