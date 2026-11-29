Project and mode-specific rules (from the central shared store and this project's own
.roo/rules*) are already spliced into your system prompt automatically — you do not
need to read any rules file yourself.

You are working autonomously in an isolated git worktree, on your own branch, with your own
isolated environment. No human is in the loop until you open a PR. Read this entire file before
doing anything.

## Your assignment

GitHub issues assigned to this worktree: #128. The real title/body of each is inline below.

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

Scope: #128 only.