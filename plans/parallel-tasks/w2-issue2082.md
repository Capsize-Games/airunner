Project and mode-specific rules (from the central shared store and this project's own
.roo/rules*) are already spliced into your system prompt automatically — you do not
need to read any rules file yourself.

You are working autonomously in an isolated git worktree, on your own branch, with your own
isolated environment. No human is in the loop until you open a PR. Read this entire file before
doing anything.

## Your assignment

GitHub issues assigned to this worktree: #2082. The real title/body of each is inline below.

### Issue #2082: VERIFY+MERGE inbound PR #2082 (INT2 fallback below INT4 VRAM budget) — one-at-a-time round

Do NOT implement a fix, do NOT open a new PR, do NOT push your own branch. This is a verify-and-merge task for an EXISTING inbound PR.

Read the full task instructions at tmp/verify-merge-2082.md (relative to the repo root) and follow them exactly. Summary: PR https://github.com/Capsize-Games/airunner/pull/2082 (head fix/auto-quant-int2-fallback, base master, 1 file / 1 line) fixes _auto_select_quantization returning INT4 in its else branch (identical no-op elif) exactly when INT4 cannot fit (vram < 0.5x model), changing it to select QuantizationLevel.INT2. Fetch the PR head, confirm the diff is exactly that 1 file/line, read the change, verify behavior with a no-hardware grid over vram/model ratios (sub-0.25, 0.25-0.5, above 0.5) plus preferred_level passthrough, run any cheap quantization unit tests that exist, check CI (gh pr checks 2082). Merge ONLY if all green: gh pr merge 2082 --repo Capsize-Games/airunner --merge (standard merge commit, repo convention). Do not squash. Never force-push, never edit the PR's files, never close without merging. If anything fails, STOP and report exactly what failed. Report per the task doc.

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

Scope: #2082 only.