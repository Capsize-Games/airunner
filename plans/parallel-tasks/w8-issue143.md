Project and mode-specific rules (from the central shared store and this project's own
.roo/rules*) are already spliced into your system prompt automatically — you do not
need to read any rules file yourself.

You are working autonomously in an isolated git worktree, on your own branch, with your own
isolated environment. No human is in the loop until you open a PR. Read this entire file before
doing anything.

## Your assignment

GitHub issues assigned to this worktree: #143. The real title/body of each is inline below.

### Issue #143: airunnerdesktop daemon: idle auto-unload env vars are dead — wire into daemon load path

**DISPATCH NOTE (orchestrator, binding):** You are working in a worktree of the
airunnerdesktop repo (Capsize-Games/airunner, origin: https://github.com/Capsize-Games/airunner.git)
at /home/joe/Projects/airunnerdesktop/.worktrees/<name>. This is the correct place for the code
change. The GitHub ISSUE itself is tracked in Capsize-Games/airunnerweb (issue #143) — when you
close out, post the closing comment and close using an explicit repo:
`gh issue close 143 --repo Capsize-Games/airunnerweb --comment "<closing report>"`.
Do NOT run a bare `gh issue close 143` from this worktree — its origin remote is Capsize-Games/airunner
and a bare close would hit the wrong repo.

BASE BRANCH: your worktree is based on `issues/w15-2026-08-18`, which contains the #140 daemon
load-path fix (commits 635fc4ff7 + 4ec072e62: the daemon registers a LLM_LOAD_SIGNAL handler in
lifecycle init — the exact load path this issue wires the env vars into). KEEP those commits intact;
do not rebase onto master, and open your PR against base `issues/w15-2026-08-18` (stacked on the
already-open PR airunner#2074 which has the same base) so your diff shows only #143's changes and the
daemon image build automatically includes #140's fix. Do NOT target master — that would fold #140's
unmerged commits into your PR.

DAEMON IMAGE REBUILD — build from YOUR WORKTREE, not the main checkout:
The deployed compose is /home/joe/Projects/airunner/.worktrees/w14/deploy/lan/daemon/docker-compose.yml
(project `lan-daemon`, container `lan-daemon-daemon-1`). Its build context defaults to the MAIN
checkout /home/joe/Projects/airunnerdesktop, which currently sits on the w15 branch with unrelated
dirty WIP — never build from there and never touch that checkout's working tree. Override the build
context to your worktree, e.g.:
    AIRUNNERDESKTOP_REPO=/home/joe/Projects/airunnerdesktop/.worktrees/<name> \
      docker compose -f /home/joe/Projects/airunner/.worktrees/w14/deploy/lan/daemon/docker-compose.yml build daemon
(or `docker build -f Dockerfile -t airunnerdesktop:daemon .` from your worktree — the compose image
name is `airunnerdesktop:daemon`). The compose already sets AIRUNNER_INSTALL_PROFILES=core,llm-native,
AIRUNNER_ENABLE_CUDA=1 and GGML_CUDA_ARCHITECTURES=120 — keep those (the rebuild is SLOW, llama-cpp-python
CUDA compile; that is expected). Then recreate:
    docker compose -f /home/joe/Projects/airunner/.worktrees/w14/deploy/lan/daemon/docker-compose.yml up -d --force-recreate daemon

LIVE VERIFY (final step, from the workstation):
1. Edit the daemon compose env (or an override) so AIRUNNER_LLM_INACTIVITY_TIMEOUT_SECONDS=120,
   recreate, confirm `docker ps` shows lan-daemon-daemon-1 healthy.
2. Send one /api/chat (model loads: daemon log line + VRAM jump via nvidia-smi; baseline was
   ~5274 MiB used with model unloaded).
3. Wait ~2.5 min with no traffic: confirm daemon logs the auto-unload and VRAM drops (nvidia-smi).
4. Send another /api/chat: model reloads and streams.
5. Restore AIRUNNER_LLM_INACTIVITY_TIMEOUT_SECONDS=600 (exactly the deployed value), recreate again,
   confirm healthy. Report the log line + VRAM numbers as live proof.

TEST ENVIRONMENT: no host python for the project; the repo venv lives in the MAIN checkout at
/home/joe/Projects/airunnerdesktop/venv (python 3.13). Run tests with:
    /home/joe/Projects/airunnerdesktop/venv/bin/python -m pytest services/tests/<affected-file-or-dir>
with PYTHONPATH pointing at your worktree's services/src, shared, native/src (editable installs
otherwise resolve to the main checkout). Repo rules are at /home/joe/Projects/airunnerdesktop/.roo/rules/rules.md
(main checkout; .roo/ is untracked so it is NOT in your worktree) — read them from there.
Mirror the #140 regression-test pattern (services/tests/workers/...) — add a regression test for the
env-var wiring into the daemon load path.

Cross-cutting (binding): testing boundary = static analysis + targeted unit tests + lint + compile;
the owner verifies runtime manually — state clearly what needs manual runtime verification.
Never use `--no-verify`; pre-commit hooks must pass. Do NOT touch: Hetzner production,
extensions/docker/ (private prod infra), host firewall/router/network config, or the open PRs
awaiting owner merge (airunner#2074). Keep the #140 fix intact in your branch and in the rebuilt image.

Closing: commit with the issue number in the message, push your branch, open the PR against base
issues/w15-2026-08-18 in Capsize-Games/airunner, then close Capsize-Games/airunnerweb#143 with the
required-template closing report (Root cause / exact fix / traced load/activity/unload path / where
the env vars are now read / fix commits / regression test result / live proof of auto-unload + reload /
PR link).

TOOL RESILIENCE: if any tool call errors once, note it briefly and CONTINUE with a different approach;
never retry the same failing command three times in a row.


---

## Issue #143: airunnerdesktop daemon: idle auto-unload env vars are dead — wire into daemon load path

## Title: airunnerdesktop daemon: idle auto-unload env vars are dead — wire AIRUNNER_LLM_AUTO_UNLOAD / AIRUNNER_LLM_INACTIVITY_TIMEOUT_SECONDS into the daemon's actual load path

**Repo where the code lives: Capsize-Games/airunner (airunnerdesktop checkout at /home/joe/Projects/airunnerdesktop).** Requirement from plans/lan-shared-edge-inference.md: the shared daemon must unload the model after 10 minutes of inactivity. E2E verification (issue #132, check 5) found the deployed daemon's auto-unload is INERT.

## Symptom

The deployed daemon (`lan-daemon-daemon-1`, headless `--ollama-mode`) hardcodes `_auto_unload_enabled=False` and `_inactivity_timeout=300`; `_start_inactivity_timer()` is never called; `AIRUNNER_LLM_AUTO_UNLOAD` and `AIRUNNER_LLM_INACTIVITY_TIMEOUT_SECONDS` are never read (verified in the running container). The daemon keeps the model loaded indefinitely.

## Background

- PR airunner#2073 (issue airunnerweb#128) added env-var support for auto-unload in `services/src/airunner_services/workers/llm_generate_worker.py` (merged), but the daemon's model lifecycle does not flow through that worker's inactivity mixin — the daemon loads via the lifecycle service (see the recent #140 fix: the daemon registers a `LLM_LOAD_SIGNAL` handler in lifecycle init; commits 635fc4ff7 / 4ec072e62). The inactivity timer must be wired where the daemon actually tracks model load/unload, or the worker must be connected to the daemon's load path.
- The requirement: model loads on first request; after 10 min (600 s) of no requests, auto-unload; next request reloads.
- Daemon compose: /home/joe/Projects/airunner/.worktrees/w14/deploy/lan/daemon/docker-compose.yml (project `lan-daemon`, container `lan-daemon-daemon-1`) — it already sets `AIRUNNER_LLM_AUTO_UNLOAD=1` + `AIRUNNER_LLM_INACTIVITY_TIMEOUT_SECONDS=600`.

## Steps

1. Trace the daemon's request→activity path: `/api/chat` (ollama-compat) and `/v1/chat/completions` (openai-compat) → the loaded-model status → where "last request" can be timestamped, and where unload is dispatched (lifecycle service `unload`/`LLM_UNLOAD_SIGNAL`, or the worker's `unload_llm`).
2. Wire the two env vars into that path: `AIRUNNER_LLM_AUTO_UNLOAD` (default off — preserve existing behavior) and `AIRUNNER_LLM_INACTIVITY_TIMEOUT_SECONDS` (default 300). Start the inactivity timer when enabled; reset the clock on every request; unload when idle ≥ timeout. Reuse the existing inactivity mixin logic where sensible (move/adapt rather than duplicate).
3. Add a regression test (mirror the #140 regression test pattern: `services/tests/workers/...`).
4. Rebuild the daemon image (airunnerdesktop repo Dockerfile, `AIRUNNER_INSTALL_PROFILES=core,llm-native`, CUDA, `GGML_CUDA_ARCHITECTURES=120`), recreate `lan-daemon-daemon-1` from the w14 compose.
5. Verify LIVE: set `AIRUNNER_LLM_INACTIVITY_TIMEOUT_SECONDS=120` in the compose, recreate, send one /api/chat (model loads), wait ~2.5 min, confirm daemon logs auto-unload + VRAM drops; next /api/chat reloads. Restore 600 and recreate.

## Report back

The traced load/activity/unload path, where the env vars now read, the fix commit(s), the regression test result, and live proof of auto-unload firing (log line + VRAM) and reload-on-next-request.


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

Scope: #143 only.