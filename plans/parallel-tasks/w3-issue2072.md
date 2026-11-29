Project and mode-specific rules (from the central shared store and this project's own
.roo/rules*) are already spliced into your system prompt automatically — you do not
need to read any rules file yourself.

You are working autonomously in an isolated git worktree, on your own branch, with your own
isolated environment. No human is in the loop until you open a PR. Read this entire file before
doing anything.

## Your assignment

GitHub issues assigned to this worktree: #2072. The real title/body of each is inline below.

### Issue #2072: VERIFY+MERGE PR #2072 (CI third-party notice contract job) — one-at-a-time round

Do NOT implement a fix, do NOT open a new PR. This is a verify-and-merge task for an EXISTING PR (the maintainer's OWN PR, author w4ffl35 == the gh-authenticated account, so updating its branch is legitimate).

Read the full task instructions at tmp/verify-merge-2072.md (relative to the repo root) and follow them exactly. Summary: PR https://github.com/Capsize-Games/airunner/pull/2072 (head issues/2059-third-party-notices-ci, base master, 1 file .github/workflows/eval-tests.yml) adds services/tests/test_third_party_notices.py to the CI contract suite so vendored dirs missing a LICENSE/THIRD_PARTY_NOTICES entry fail CI. The PR was CONFLICTING against master: first bring its branch up to date (fetch origin issues/2059-third-party-notices-ci, rebase onto current origin/master resolving conflicts to keep BOTH the added test-file line and current master's workflow content, push back with --force-with-lease ONLY), confirm it becomes MERGEABLE, then verify: git diff shows only the 1 workflow file changed; run venv/bin/python scripts/check_third_party_notices.py (expect exit 0) and venv/bin/python -m pytest services/tests/test_third_party_notices.py -q (expect 4 passed); validate the workflow YAML; check CI (gh pr checks 2072). Merge ONLY if all green: gh pr merge 2072 --repo Capsize-Games/airunner --merge (standard merge commit, repo convention). Do not squash. Do NOT post comments, do NOT close without merging, never bare-force-push, do not edit files other than resolving the legit rebase conflict on the PR's own branch. If anything fails, STOP and report exactly what failed. Report per the task doc.

## Environment

Workspace root: this worktree (branch: current branch). All file/command tools are scoped to
this worktree. Commit per logical unit with the issue number in the message.

## Scratch

Any scratch/temporary files (probe scripts, one-off data dumps, intermediate output) go in
`<workspace>/.headlesscode/scratch/` — NEVER write to `/tmp` or any other path outside this
worktree. `/.headlesscode/` is gitignored, so scratch there needs no ignore rule.

## Workflow

1. Read each assigned issue's inline body above and the relevant source files.
2. Implement the change following the project's own conventions and the rules files.
3. Verify for real (run the project's tests / boot check) and capture the output.
4. Commit with the issue number referenced, one logical change per commit.
5. Push the branch and open a PR (ready, not draft).
6. Post the closing comment below on each issue, then close it.

## Required comment template

Your issue-closing comment must use this exact structure (every section present; a section can
be 'N/A' with a reason, but a missing section is itself a review finding):
```
## Issue <n> — Closing Report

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

Once every assigned issue is closed with the template above:
1. Finish with attempt_completion and a full summary of what you changed, the real baseline
   numbers, the boot check, and the PR link(s).
2. The harness records your completion automatically (exit code + .harness.done marker) —
   no separate phone-home step is needed.
3. Do not start on any issue not assigned to this worktree.

Scope: #2072 only.