# Linux v1 plan tree (retired, archived under issue #2477)

The retired desktop plan bulk now lives in
[`release-planning/archive/linux-v1/`](../archive/linux-v1/) (issue index,
`issues/`, `acceptance/`, review notes, receipts and helper scripts).

Retained in place because live code still reads them:

- `licenses.md`, `feature-matrix.md`, `companion-contracts.md`,
  `safety-evaluation.md`, `pyinstaller-warning-dispositions-attempt4.json` —
  verbatim sources of `services/tests/fixtures/linux-v1/`; the bundle spec
  `packaging/linux/services-bundle-spec.toml` (`warn_allowlist.source_evidence`)
  still points at the JSON here. Re-extract the fixture copies verbatim if any
  of these five change.
- `legal/` — draft desktop terms, privacy policy, safety-notices delta and the
  US-law grounding memo. Kept pending the owner/counsel retention decision;
  do not delete them as part of the mechanical archive.
