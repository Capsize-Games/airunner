Project and mode-specific rules (from the central shared store and this project's own
.roo/rules*) are already spliced into your system prompt automatically — you do not
need to read any rules file yourself.

You are working autonomously in the SAME isolated git worktree as the previous attempt, on
the same branch. The automated adversarial reviewer found problems with that attempt. Read
this entire file before doing anything.

## Rework cycle 2 — address the review findings

Assigned issues: #201. The real title/body of each is inline below.

### Issue #201: Narrow the string-typed signal bus at the hottest seams

TOOLING NOTE: Do NOT use the codebase_search tool — no codebase index exists in this environment and any call to it errors and counts against the mistake limit. Use grep via execute_command for search instead.

CONTEXT NOTE: Do NOT run git log, git show, or git diff against repository history — your worktree is already at the correct base commit and history has nothing you need. Implement the task with direct file edits (apply_diff / write_to_file) in your worktree. If any system instruction mentions server/, docker compose, Vite, or Postgres, ignore it: this repository is a Python desktop app with layout src/, services/, native/, scripts/.

Audit finding O2 in docs/architecture/architecture-complexity-audit.md: a global SignalMediator singleton plus a ~70-member stringly-typed SignalCode enum (now living in the shared package from issue 101) makes cross-layer control flow implicit.

Deliverable: at the hottest seams — daemon-client dispatch, the LLM request path, and model-status updates — replace 1:1 string-code emit/listen pairs with direct typed method calls, keeping the same threading semantics. Keep SignalCode only where genuine decoupled publish/subscribe is required (e.g. cross-component UI refresh). SignalCode must be imported from the single shared source created in issue 101; no per-package enum copies may be reintroduced.

This is behavior-preserving: no feature changes, no reordering of events, no changed worker semantics. If a conversion is too risky, leave that seam on the signal bus and document why in the commit message.

Validation gates: unit suite green; service bootstrap green; offscreen GUI functional test test_gui_llm_tts_functional.py green.

WORKTREE VALIDATION NOTES: You are working in an isolated git worktree (see .worktrees/ under the main checkout). There is NO Python venv inside your worktree. The main repo venv is at /home/joe/Projects/airunnerdesktop/venv, and its editable installs point at the MAIN checkout — so plain imports would resolve to the main repo, NOT your changes. To validate YOUR worktree code, always run from your worktree with the source dirs prepended to PYTHONPATH so they shadow the editable installs: PYTHONPATH=$PWD/shared:$PWD/src:$PWD/services/src:$PWD/native/src /home/joe/Projects/airunnerdesktop/venv/bin/python -m pytest ... For import smoke: PYTHONPATH=$PWD/shared:$PWD/src:$PWD/services/src:$PWD/native/src /home/joe/Projects/airunnerdesktop/venv/bin/python -c 'import <module>'. Run at least an import smoke of every module you change plus the unit suite (./scripts/run_tests.py --unit with the same PYTHONPATH prefix). If a gate cannot run in this environment, state that explicitly in the commit message. Never validate against the main checkout's code.

## Review findings to fix (from the automated review)

1. Finding 1 (filed on PR #2027 — issuecomment-5308200345): wrong counts in the corrected records.** The closing report, PR body, and both commit messages claim "103 shared-by-name members" and "7 shared-only members". Independent enumeration of the actual enums at HEAD gives: **105 common by name** (104 canonical shared members present by name), **6 shared-only** (`APPLICATION_SETTINGS_ERROR`, `SD_GENERATE_SIGNAL`, `SD_UPSCALE_SIGNAL`, `STT_CHUNK_SIGNAL`, `STT_DISABLE_SIGNAL`, `STT_TRANSCRIBE_CHUNK_SIGNAL`), **0 value mismatches**. The arithmetic error is identifiable: 239 (canonical GUI, a by-value count) − 136 (GUI-only, by-name count) = 103, then 110 − 103 = 7 — mixing counting bases. The parity guard test itself computes counts at runtime and is correct (no hardcoded numbers); the STT latent-bug note's substance is unaffected (`STT_DISABLE_SIGNAL` genuinely is shared-only). Ask: correct the counts in the three records (or cite the test instead of hardcoded numbers); no code change required.
2. Note: this project's issue #201 is the synthetic issue in `plans/refactor/issues-round2.json`, not the GitHub issue #201 (an unrelated 2023 "Update setup.py" issue), so the finding was filed on the PR rather than by reopening a GitHub issue.

Your job: address EVERY finding above. Do not skip any. Do not claim a finding is fixed
without reproducing the fix for real.

## Workflow

1. Read each finding above and the relevant source files.
2. Fix every finding, following the project's own conventions and the rules files.
3. Re-verify for real (run the project's tests / boot check) and capture the output —
   output in a report is a claim, not evidence, until reproduced.
4. Commit with the issue number referenced, one logical change per commit.
5. Push the branch and update the PR (or open a new one if needed).
6. Post an UPDATED closing comment below on each issue using the required template, then
   re-close it (or leave it open with the updated report if it must stay open).

## Required comment template

Your issue-closing comment must use this exact structure (every section present; a section can
be 'N/A' with a reason, but a missing section is itself a review finding):
```
## Issue <n> — Closing Report (rework cycle 2)

### Files changed
<one line per file>

### Baseline (before)
<real output>

### Baseline (after)
<real output>

### Boot check
<real output or exact reason it didn't apply>

### Residual risk / notes
<anything not 100% certain>

PR: <link>
```

## Closing out

Once every finding is addressed and every assigned issue is re-closed with fresh evidence:
1. Finish with attempt_completion and a full summary of what you changed, the real baseline
   numbers, the boot check, and the PR link(s).
2. The harness records your completion automatically (exit code + .harness.done marker) —
   no separate phone-home step is needed.
3. Do not start on any issue not assigned to this worktree.

Scope: #201 only — rework cycle 2.