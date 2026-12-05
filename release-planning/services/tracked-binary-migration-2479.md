# Tracked-binary migration watch (issue #2479)

About 174M of release-input binaries are tracked in git. Target state: move
them to immutable release artifacts (or LFS) with a fetch step in the
affected workflows (`libzim-candidate-validation.yml`, `eval-tests.yml`,
`pypi-dispatch.yml`), keeping hash verification intact. No history rewrite
without an explicit owner decision: removal happens by owner-approved
deletion, never by rewriting published commits.

## Inventory at review time (2026-11-29)

`package/wheelhouse/` — 10 reviewed `.whl` files plus provenance sidecars:

- `accelerate-1.14.0+capsize.1`, `compel-2.4.0+capsize.1`,
  `docopt-0.6.2`, `kornia_rs-0.2.0+capsize.2`,
  `langgraph_sdk-0.4.6+capsize.1`, `libzim-3.7.0+capsize.2` (21M),
  `lingua_language_detector-2.1.0+capsize.1` (92M),
  `primp-2.0.1+capsize.2` (7.0M), `psycopg-3.3.7`,
  `tokenizers-0.23.1+capsize.1`
- Each wheel has a `.json` provenance sidecar and its license retained
  alongside (`*-LICENSE`, `LICENSE-MIT`).

`package/source-bundles/libzim-3.7.0-native-9.3.0/input-sources/`:

- `icu4c-79.1-sources.tgz` (27M), `libzim-9.3.0.tar.gz`,
  `python-libzim-3.7.0-capsize.tar.gz`, `util-linux` (debian + orig, 9.1M),
  `xapian-core-1.4.32.tar.xz` (3.2M), `xz-5.2.11.tar.xz` (1.3M),
  `zlib` (debian + orig, 1.3M), `zstd-1.5.4.tar.gz` (2.1M).

`packaging/ci-fixtures/published-prior/airunner_6.1.3-3_all.deb` (1.4M) is a
CORE upgrade-test fixture, not a release payload; it stays tracked.

## Migration enforcement in this change

- `pypi-dispatch.yml` (`linux-candidate`) records a per-run
  `tracked-binary-inventory.txt` (exact `git ls-files -s` set plus byte
  totals) in the candidate input audit, so growth or shrinkage of the tracked
  set is visible on every release run until the fetch-from-artifact step
  replaces these paths.
- `libzim-candidate-validation.yml` records the same
  `tracked-binary-inventory.txt` (same path set, for direct comparison)
  in its own run-temp audit, so the libzim-gated wheelhouse changes that
  this workflow validates are also watched per run.
- The artifact manifests (`package/linux-*-artifact-sources.json`) already
  distinguish `repo_wheelhouse` from `https` sources with per-file SHA-256
  and size; the fetch step must verify those digests before install, exactly
  as the current staging scripts do.

## Forward migration executed 2026-12-05 (owner direction: forward-only, no history rewrite)

- Immutable release `vendor-binaries-v1`
  (https://github.com/Capsize-Games/airunner/releases/tag/vendor-binaries-v1)
  holds the 14 tracked binaries (2 wheelhouse wheels + 12 libzim
  input-sources) plus `SHA256SUMS` and `vendor-manifest.json`
  (repo_path + sha256 + size per file). History is untouched.
- `scripts/fetch_vendor_binaries.py` (stdlib only) restores absent
  files to their in-tree paths with SHA-256 verification; existing
  files with matching digests are never re-downloaded; any mismatch
  aborts before install. Proven: 14 restored + verified, second run
  is a no-op.
- `scripts/libzim_candidate_probe.py` calls the fetcher at startup
  (guarded import) so local runs keep working on a fresh clone.
- The 14 binaries are deleted from git in the same change; licenses,
  manifests, provenance sidecars, the `.deb` upgrade fixture and the
  per-run `tracked-binary-inventory.txt` audit stay tracked.

### Workflow fetch step (for pypi-dispatch.yml, libzim-candidate-validation.yml, eval-tests.yml)

Workflows cannot be edited from this change (CI files are owner-gated);
add this step before any job that reads the vendor paths:

```yaml
- name: Fetch vendor binaries
  run: python3 scripts/fetch_vendor_binaries.py
```

The helper exits non-zero on any digest mismatch, failing the job
before install. It is idempotent and network-minimal (skips verified
files). Until these steps land, the deletion commit must not merge —
CI jobs that read the vendor paths would fail on a fresh clone.
