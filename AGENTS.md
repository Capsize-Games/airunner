# AGENTS.md — airunnerdesktop

Canonical, tool-neutral instructions for AI agents working in this
repository. Picked up by Muse, Codex, and other harnesses — this is
the only hand-edited instruction file. The old `.roo/` rules and
`.roomodes` were removed; do not recreate them.

Composed from the fleet standards (`CAPSIZE_PROJECT_STANDARDS.md`),
the shared Python conventions used across `~/Projects` (notably
`airunnerweb/AGENTS.md`), this repo's `CONTRIBUTING.md`, and the
retired `.roo/rules/` content worth preserving.

**License:** Apache-2.0. Preserve `LICENSE`, upstream copyright
notices, and `THIRD_PARTY_NOTICES.md`. Never relicense vendored or
third-party code. Keep model weights, credentials, private policy
data, customer data, and local runtime state out of commits.

---

## 1. What this repo is

Headless model service and API (`Capsize-Games/airunner`), consumed
by airunnerweb. Contributions target the service, its Python
launcher, native sidecar integration, packaging, or docs. The former
Qt desktop code is not part of the active product.

```
services/src/airunner_services/  ← service source
services/tests/                  ← test suite (plain `pytest` collects this)
native/                          ← native sidecar
scripts/                         ← dev, CI, quality, orchestration helpers
docs/                            ← subsystem guides, audits, policies
release-planning/services/       ← service architecture
tmp/                             ← scratch output (gitignored, stays in-repo)
.worktrees/                      ← agent worktrees (gitignored)
plans/                           ← planning work orders (historical + active)
```

## 2. Read before changing code

- `CONTRIBUTING.md` — environment setup, contributor path, PR flow.
- `SECURITY.md` — vulnerability reporting (private advisories only).
- `README.md` and `scripts/run.sh` — actual invocation, before assuming.
- `docs/` for the subsystem you touch (`error-handling-policy.md`,
  `architecture/`, subsystem guides). When a task touches an area with
  a doc, skim it first instead of re-deriving everything by grep.

## 3. Environment

- New Python environments use `uv`, inside the project (`.venv`):
  `uv venv --python 3.13.5 .venv`, then install per `CONTRIBUTING.md`.
  Never install into the system interpreter; never create environments
  in `/tmp`.
- Package metadata requires Python ≥ 3.13.3; Linux CI uses 3.13.5.
- Base metadata requires `airunner-common~=6.1.8` via the reviewed
  wheel (see `CONTRIBUTING.md`); PyPI publication is paused. Do not
  start contributor work with the `headless`, `desktop`, or
  `tts-python` extras.
- Don't assume a GPU or display. GUI-dependent paths may need
  `--headless` or an offscreen Qt platform plugin.
- Do not start a real model or service for a docs-only or ordinary
  small code change. Some suites need native sidecars, model files, or
  GPU hardware — a skip or absent model does not verify that workload.

## 4. Host boundaries

**Never modify host system settings**: firewall rules, network
configuration, `/etc/hosts`, system packages, Docker daemon config,
VPN settings. Connectivity or environment problems are the human's to
diagnose — report the symptoms and stop.

- Write scratch output to `tmp/` at the repo root, never `/tmp` or
  another system-wide temp directory.
- Create git worktrees under `.worktrees/` inside this repo, never as
  sibling directories outside it.

## 5. Tests

Run a focused service test after dependencies are available:

```bash
.venv/bin/python -m pytest services/tests/test_service_bootstrap.py -q
```

- A skip is not a pass — quote the exact output, including skips and
  unavailable resources. Check `scripts/` first for an existing runner
  before reasoning one out by hand.
- Every behavior change ships tests for the paths it touches:
  **happy** (valid input succeeds, result asserted), **sad**
  (expected error, empty, boundary, illegal state — handled outcome
  asserted), **bad** (invalid/hostile input rejected safely: no crash,
  no partial write, no leak). Bug fixes start from a failing test.
- Coverage config is in `.coveragerc`. Coverage must be real:
  assertion-free tests do not count; no blanket no-cover gaming; never
  lower a threshold to pass.
- Use the quality reports as advisory review tools, not gates to game:
  `scripts/code_quality_report.py`, `scripts/services_complexity_report.py`.
  Review analyzer findings before changing code to satisfy a heuristic.
- The complexity report labels Xenon unavailable when the executable
  is absent — that status is not a passing check.

## 6. Python code style

- PEP 8. Line length **79** (per `pyproject.toml`). File **250** lines
  max, class **200** max, function/method **20** max. One class per
  file. Type hints on new public interfaces; keep functions focused.
- **Never use `# noqa` comments** — fix the underlying issue instead.
- **Never use stopgaps, shims, or monkeypatches** — implement the
  correct first-class solution.
- `pyproject.toml` holds the mypy baseline (graduating toward strict).
  Never weaken checker config or suppress a finding to get a merge
  through — fix the check or the code instead.

## 7. Logging, security, paths

- Never log prompts, conversation bodies, transcriptions, tool
  payloads, API responses, filesystem paths, tokens, secrets, or other
  user content. Log counts, sizes, IDs, hashes, timing, and state
  transitions — not raw content. Service log helpers:
  `services/src/airunner_services/utils/application/log_hygiene.py`.
- Validate all user-controlled local paths before use; never traverse
  outside the app's configured base/data directory. Filesystem policy
  helpers: `services/src/airunner_services/runtimes/file_policy.py`.
- Route user-supplied remote URLs through
  `services/src/airunner_services/url_safety.py`.
- Never commit or hardcode API keys, tokens, or credentials — use
  `.env`/environment variables (see `.env.example`).
- Preserve authenticated non-loopback behavior, data boundaries, and
  migration safety.
- Do not claim a model, hardware matrix, language, privacy property,
  or safety outcome is supported unless implementation plus
  verification evidence establishes it.

## 8. Prefer scripts over repeated manual work

`scripts/` exists for exactly this: if you are about to run the same
multi-step shell/verification/analysis sequence more than once or
twice (a boot check, a baseline test run, a log-diagnosis routine, a
repeated grep-and-check pattern), check `scripts/` for one that
already does it; if none fits, consider scripting it for next time
instead of re-deriving it by hand every time. A script is
deterministic, fast, cheap, and reviewable.

## 9. Verification and honesty

- Ground every claim about code, tests, or tools in what you actually
  read or ran. Docs and comments state intent and can be stale — the
  code is the source of truth.
- Verify by running the repo's own tests for the touched area before
  finishing. If a relevant test fails or was never run, the task is
  not done.
- When a change can only be verified on a deployment or with hardware
  you lack, state plainly what needs manual/runtime verification
  instead of implying it passed.
- Never claim personal human review or human-executed testing that did
  not occur.

## 10. Committing

- Make a focused change; update related docs when behavior or commands
  change. Open a pull request against the current base branch and
  respond to review feedback. Start from the current default or
  protected branch — do not assume its name.
- Commit and push completed work; do not leave changes uncommitted
  awaiting instruction. Report the exact check results in the PR.
- Never use `--no-verify` or skip a failing hook without explicit
  instruction. Never force-push, and never `git reset --hard` /
  `git clean` without checking `git status` first.
- A red check may be pre-existing — describe what you observed rather
  than force-pushing around it. Fix code-related failures; preserve
  unrelated work.

## 11. Language

Docs, interfaces, prompts, status messages, and new code comments are
in English.
