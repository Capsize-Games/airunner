Project and mode-specific rules (from the central shared store and this project's own
.roo/rules*) are already spliced into your system prompt automatically — you do not
need to read any rules file yourself.

You are working autonomously in the SAME isolated git worktree as the previous attempt, on
the same branch. The automated adversarial reviewer found problems with that attempt. Read
this entire file before doing anything.

## Rework cycle 1 — address the review findings

Assigned issues: #128. The real title/body of each is inline below.

### Issue #128: airunnerdesktop: make LLM idle auto-unload env-configurable (10-min timeout for LAN daemon)

**DISPATCH NOTE (orchestrator):** You are running in a worktree of the airunnerdesktop repo (Capsize-Games/airunner, origin: https://github.com/Capsize-Games/airunner.git) at /home/joe/Projects/airunnerdesktop/.worktrees/<name>. This is the correct place for the code change. The GitHub ISSUE itself is tracked in Capsize-Games/airunnerweb (issue #128) — when you close out, post the closing comment and close using an explicit repo: `gh issue close 128 --repo Capsize-Games/airunnerweb --comment "<closing report>"` (paste your closing report as the comment). Do NOT run a bare `gh issue close 128` from this worktree — its origin remote is Capsize-Games/airunner and a bare close would hit the wrong repo. Your PR/branch should still be against Capsize-Games/airunner (this repo).

---

## Title: airunnerdesktop: make LLM idle auto-unload env-configurable (10-min timeout for LAN daemon)

**Repo where the code lives: Capsize-Games/airunner (the airunnerdesktop checkout at /home/joe/Projects/airunnerdesktop).** Full context: `plans/lan-shared-edge-inference.md` in this repo (Capsize-Games/airunnerweb), work item W1 + decision D1/D3.

## What / why

The LAN architecture runs an airunnerdesktop headless daemon on the workstation as the shared inference host for the uwuchat and headlesscode websites. The daemon must unload the local GGUF model after 10 minutes of inactivity. Today the idle auto-unload exists but is **hardcoded off with a 5-minute timeout**.

## Change

File: `services/src/airunner_services/workers/llm_generate_worker.py` (in the airunnerdesktop checkout, NOT this repo).

1. `_auto_unload_enabled` (currently `False` at ~line 99): read from env —
   `os.environ.get("AIRUNNER_LLM_AUTO_UNLOAD", "0") == "1"`. Default stays OFF so all existing deployments behave identically.
2. `_inactivity_timeout` (currently `300` at ~line 98): read from env —
   `int(os.environ.get("AIRUNNER_LLM_INACTIVITY_TIMEOUT_SECONDS", "300"))`. Default stays 300; our daemon deployment sets 600 (10 min).
3. Fix the hardcoded log message in `_start_inactivity_timer()` (~line 278, "LLM auto-unload timer started (5 minute timeout)") to log the actual configured timeout value.
4. Verify `_update_activity_timestamp()` is called on every request that reaches the worker (trace the OpenAI/Ollama compat routes in `services/src/airunner_services/api/routes/legacy_llm_compat.py` -> `app.llm.send_request` -> worker signal handler) so the 10-minute clock resets on any request. Add a call if missing.

## Tests

- Env parsing: unset -> off / 300; `AIRUNNER_LLM_AUTO_UNLOAD=1` + `AIRUNNER_LLM_INACTIVITY_TIMEOUT_SECONDS=600` -> on / 600.
- Inactivity check fires `unload_llm()` exactly at the boundary (inactive_time >= timeout) and not before.
- Existing worker tests still pass.

## Verification

- `python -m pytest services/tests/` for the affected worker tests (or repo test runner equivalent).
- `git status` clean of unrelated changes.

## Report back

- Exact lines changed in `llm_generate_worker.py`.
- The env vars introduced and their defaults.
- Confirmation the activity timestamp is refreshed per request (with the call-site traced).


## TEST ENVIRONMENT (orchestrator dispatch note — read BEFORE probing for python)
- There is NO python on the host PATH and none in this worktree.
- The repo virtualenv lives in the MAIN checkout at /home/joe/Projects/airunnerdesktop/venv (python 3.13). Run tests with: /home/joe/Projects/airunnerdesktop/venv/bin/python -m pytest services/tests/<file-or-dir> (e.g. the worker tests).
- The repo rules are at /home/joe/Projects/airunnerdesktop/.roo/rules/rules.md (main checkout; .roo/ is untracked so it is NOT in this worktree) — read it from the main checkout when needed.
- Do not waste iterations probing for interpreters: if a command fails, read the repo README/rules for the intended runner instead of retrying variants.

## TOOL RESILIENCE (orchestrator dispatch note)
- codebase_search has a local index (ollama) — it should work. If ANY tool call errors once, note it briefly and CONTINUE with a different approach (read_file / grep / list_files); never retry the same failing command three times in a row — three consecutive tool errors abort the session.

## Review findings to fix (from the automated review)

1. ### FINDING — core feature not wired into the daemon lifecycle (issue #128 reopened)
2. The closing report claims: "`start_worker_thread()` (lines 425–430): calls `_start_inactivity_timer()` when `_auto_unload_enabled`, wiring the daemon start hook to the timer."
3. This is false. **No production code calls `LLMGenerateWorker.start_worker_thread()`.** The daemon bootstrap instantiates the worker via `create_worker` (`services/src/airunner_services/utils/application/create_worker.py:27` connects `worker_thread.started.connect(worker.run)`), and `Worker.run()` (`services/src/airunner_services/workers/worker.py:78-86`) never calls `start_worker_thread()` — it only processes the queue. A repo-wide grep (`src/ services/ native/ shared/`) shows the only callers of `start_worker_thread()` on this worker are the new test file. Empirical probe confirmed: after `create_worker(LLMGenerateWorker)` with `AIRUNNER_LLM_AUTO_UNLOAD=1`/`600`, `worker._inactivity_timer is None`; the timer only appears after manually calling `start_worker_thread()`.
4. Net effect: with the env vars set, the daemon still never starts the inactivity timer, `_check_inactivity()` never fires, and the model is never auto-unloaded after 10 minutes — the issue's core requirement remains unmet. The pre-existing code was already dead; this PR reads the env vars correctly but does not actually wire the feature up. Reopened with file:line evidence and three concrete remediation options (start the timer from `CoreLifecycleService.initialize()`, from the worker's own `run()`/`preprocess()`, or from a real daemon start hook) plus a test that exercises the real bootstrap path. See the reopen comment on Capsize-Games/airunnerweb#128.

Your job: address EVERY finding above. Do not skip any. Do not claim a finding is fixed
without reproducing the fix for real.

## Scratch

Any scratch/temporary files (probe scripts, one-off data dumps, intermediate output) go in
`<workspace>/.headlesscode/scratch/` — NEVER write to `/tmp` or any other path outside this
worktree. `/.headlesscode/` is gitignored, so scratch there needs no ignore rule.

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
## Issue <n> — Closing Report (rework cycle 1)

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

Scope: #128 only — rework cycle 1.