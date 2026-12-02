# `httpcore` 1.0.9 input review

## Reviewed input

- Distribution: `httpcore==1.0.9`, BSD-3-Clause, from the canonical
  [`encode/httpcore` repository](https://github.com/encode/httpcore).
- The official upstream release tag `1.0.9` resolves to source commit
  `98209758cc14e1a5f966fe1dfdc1064b94055d8c`; this was checked with a read-only public API query of
  the upstream repository.
- Sdist SHA-256: `6e34463af53fd2ab5d807f399a9b45ea31c3dfa2276f15a2c3f00afff6e176e8`.
- Built wheel: `httpcore-1.0.9-py3-none-any.whl`, SHA-256 `2d400746a40668fc9dec9810239072b40b4484b640a8c38fd654a024c7a1bf55`.
- `httpcore` is required at runtime by `httpx`; the Linux services
  freeze gate rejects any closure that names `httpx` without a
  hash-locked `httpcore` beside it. No first-party file imports it
  directly; it enters the frozen Linux CORE closure only as that
  transitive requirement. This review covers only the exact pinned
  version named here.

## Source and artifact checks

The artifact set was taken from the official PyPI files and compared
against the release tag snapshot. 33 sdist files also present in
the tagged tree match byte-for-byte; 0 files differ. Tag-only
entries are documentation, CI workflows, and maintainer scripts. The
sdist carries no agent-instruction files.

`LICENSE.md` in the sdist names BSD-3-Clause. The sdist declares no
build backend extensions, no C extensions, and no bundled submodules;
its only runtime requirements are `certifi` and `h11`.

A text search of the runtime package found no telemetry, tracking,
analytics, beacon, or reporting calls. All network paths are the
documented low-level HTTP behavior that `httpx` already relies on.
No background reporting paths were found in the inspected runtime
code.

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
