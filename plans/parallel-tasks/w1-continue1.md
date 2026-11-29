Project and mode-specific rules (from the central shared store and this project's own
.roo/rules*) are already spliced into your system prompt automatically — you do not
need to read any rules file yourself.

You are working autonomously in the SAME isolated git worktree as the previous session(s), on
the same branch (`issues/w1-2026-08-17`, pushed to origin at tip `e9ddeff55`). The previous
session was cut short: it tripped the harness's bounded-failure guard (3 consecutive tool
errors) — the errors were caused by writing scratch files to `/tmp`, which the sandbox
rejects, and by brittle `pkill`-based verification chains returning non-zero. That was an
environmental stumble, NOT a fault in the task or the code, and NOT a review verdict. Its
partial work is still on disk (commits below) — pick up exactly where it left off. Read this
entire file before doing anything.

## Continuation cycle 1 — complete the task

Assigned issues: #2029, #2037, #2039, #2054. The real title/body of each is inline in the
worktree's `ORCHESTRATOR_TASK.md`; key acceptance criteria are restated below.

### What the previous session already completed (verified, committed, pushed)

- `fac1553c2` — fix(services): lazy torch imports for GUI/CI torch-free installs (#2037, #2054)
  (this is the #2037 dependency fix: GUI no longer hard-fails import when torch is absent,
  and eval-tests.yml can run torch-free)
- `e9ddeff55` — fix(docker): add PyTorch CUDA index for services install (#2039)
  (Dockerfile now points the services install at the cu129 index; this is the #2039 install fix)

### Remaining work

1. **Issue #2029 — downloads SSRF + arbitrary file write (SEC, Critical).** The production
   fix already landed on master in audit commit `6a0885ecd` (services/downloads/civitai.py
   and job_service.py: redirect-hop validation, redirect caps, output-path constraint
   against traversal/symlink escapes, plus services/tests/test_download_security.py).
   Your job: VERIFY that fix against YOUR worktree (the commits above sit on top of
   `6a0885ecd`), run `test_download_security.py` plus the URL-download functional tests,
   and close any gap you find (missing SSRF blocklist for private/loopback/link-local/
   cloud-metadata ranges, path-sanitization holes). Add tests if a case is uncovered.
2. **Issue #2054 — eval-tests.yml fresh-clone reliability.** The audit commit rewrote
   eval-tests.yml paths/extras/pytest. Verify the workflow file references only real paths
   and real extras (`analysis` on the root package; services extras from package_metadata),
   and that `pytest` is installable via the documented dev extra. Fix any leftover phantom
   path or non-existent extra.
3. **Validation gates** (run from the worktree, with the PYTHONPATH prefix below):
   - `services/tests/test_download_security.py` green.
   - Downloader-related services tests green.
   - The relevant eval-tests.yml commands, adapted to a real shell, complete without
     "extra not found" or phantom-path errors.
4. **Finish the round the way the pipeline expects:** push any new commits, OPEN THE PR
   against `master` with a full description, and CLOSE issues #2029, #2037, #2039, #2054
   with the required closing-report template as a comment on each (files changed / baseline
   before / baseline after / boot check / residual risk / PR link). Only close an issue once
   its acceptance criteria are actually verified.

### ENVIRONMENT CONSTRAINT (operator feedback, 2026-08-18)

- **NEVER launch the airunner GUI application** — no `python -m airunner`, no
  `scripts/run.sh`, no `airunner` CLI, no `docker compose up` GUI path. The app
  hangs on its splash screen in this environment and any such launch will stall
  you. Verify with headless/offscreen pytest runs and import smokes only
  (PYTHONPATH prefix below). If a test needs the GUI runtime, use
  `QT_QPA_PLATFORM=offscreen` and never let a GUI launch block your session.

### TOOLING NOTES (these killed the previous session — heed them)

- **NEVER write scratch files to `/tmp`** — the sandbox rejects any file-edit outside the
  workspace and each rejection counts toward the consecutive-mistake limit that aborts you.
  Use a `tmp/` directory INSIDE the worktree for scratch files (create it if needed).
- **Avoid brittle shell chains** that can return non-zero spuriously (e.g. `pkill -f`,
  `kill %1` when the job may already be gone). If you must kill a background process, guard
  with `|| true` and never let a cleanup command's exit code count as a mistake.
- **Do NOT use the codebase_search tool** — no codebase index exists in this environment and
  any call to it errors and counts against the mistake limit. Use grep via execute_command.
- **Do NOT run git log/git show/git diff against repository history** — the worktree is at
  the correct base; use direct file edits (apply_diff / write_to_file) for changes.

### WORKTREE VALIDATION NOTES

You are working in an isolated git worktree (see .worktrees/ under the main checkout). There
is NO Python venv inside your worktree. The main repo venv is at
/home/joe/Projects/airunnerdesktop/venv, and its editable installs point at the MAIN
checkout — so plain imports would resolve to the main repo, NOT your changes. To validate
YOUR worktree code, always run from your worktree with the source dirs prepended to
PYTHONPATH so they shadow the editable installs:
`PYTHONPATH=$PWD/shared:$PWD/src:$PWD/services/src:$PWD/native/src /home/joe/Projects/airunnerdesktop/venv/bin/python -m pytest ...`
Run at least an import smoke of every module you change plus the download-security test
suite. If a gate cannot run in this environment, state that explicitly in the commit
message. Never validate against the main checkout's code.
