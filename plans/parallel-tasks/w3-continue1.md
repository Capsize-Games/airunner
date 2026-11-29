Project and mode-specific rules (from the central shared store and this project's own
.roo/rules*) are already spliced into your system prompt automatically — you do not
need to read any rules file yourself.

You are working autonomously in the SAME isolated git worktree as the previous session(s), on
the same branch (`issues/w3-2026-08-17`, currently at base `6a0885ecd`, nothing pushed yet).
The previous session was cut short: it tripped the harness's bounded-failure guard (3
consecutive tool errors) while doing end-to-end install verification — the errors came from
scratch venvs/servers under `/tmp` (which the sandbox rejects) and brittle `pkill`-based
cleanup chains returning non-zero. That was an environmental stumble, NOT a fault in the
task or the code, and NOT a review verdict. Its partial work is still on disk as UNCOMMITTED
edits — pick up exactly where it left off. Read this entire file before doing anything.

## Continuation cycle 1 — complete the task

Assigned issues: #2061, #2067. The real title/body of each is inline in the worktree's
`ORCHESTRATOR_TASK.md`; acceptance criteria are restated below.

### Current state on disk (previous session's uncommitted work — do not discard)

The worktree has uncommitted modifications from the previous session:
- `M .github/workflows/pypi-dispatch.yml` — PyPI workflow changes (publish the artifact set
  the README documents — #2061)
- `M README.md` — install instructions + `/home/joe` example replacement (#2061, #2067)
- `M native/setup.py`, `M native/pyproject.toml` — native package metadata
- `M services/setup.py`, `M services/pyproject.toml` — services package metadata
- `M shared/airunner_common/package_metadata.py` — shared metadata
- untracked: `MANIFEST.in`, `native/MANIFEST.in`, `services/MANIFEST.in`,
  `shared/MANIFEST.in`, `shared/README.md`

Review these edits carefully (they may be incomplete or contain half-finished chains from the
aborted session), fix them up, and commit them with a clear message referencing the issues.

### Remaining work

1. **Issue #2061 — README install instructions reference non-existent extras (DOCS,
   Critical).** The README must document install commands that actually work against the
   published artifacts: `airunner`, `airunner-services[real-extras...]`, `airunner-native`,
   `airunner-common`. Either document the real packages (Option A) or make the PyPI workflow
   publish the full artifact set (Option B) — the previous session was working Option B via
   pypi-dispatch.yml + MANIFEST.in files. Whatever you land on, both the README and the
   workflow must agree, and the documented commands must be verifiable from a clean
   environment (see TOOLING NOTES for how to do this without /tmp).
2. **Issue #2067 — `/home/joe` example paths in docs (docs).** Replace the `/home/joe/...`
   examples in `README.md` (Ollama-mode section) and the `airunner_headless.py` docstring
   (services/src/airunner_services/bin/airunner_headless.py) with `~/...` or
   `<your-home>/...` placeholders. Verification: `grep -n 'home/joe' README.md
   services/src/airunner_services/bin/airunner_headless.py` returns no matches.
3. **Validation gates:**
   - `grep -n 'home/joe' README.md services/src/airunner_services/bin/airunner_headless.py`
     → no matches (or grep 'home/joe' across shipped docs → none).
   - The README install commands resolve against the real packages/extras (a wheel-extras
     check of the built artifacts is sufficient; a full pip install is optional if the
     environment cannot do it — state that in the commit message).
4. **Finish the round the way the pipeline expects:** commit, push the branch, OPEN THE PR
   against `master` with a full description, and CLOSE issues #2061 and #2067 with the
   required closing-report template as a comment on each (files changed / baseline before /
   baseline after / boot check / residual risk / PR link). Only close an issue once its
   acceptance criteria are actually verified.

### ENVIRONMENT CONSTRAINT (operator feedback, 2026-08-18)

- **NEVER launch the airunner GUI application** — no `python -m airunner`, no
  `scripts/run.sh`, no `airunner` CLI, no `docker compose up` GUI path. The app
  hangs on its splash screen in this environment and any such launch will stall
  you. Verify with headless/offscreen pytest runs and import smokes only
  (PYTHONPATH prefix below). If a test needs the GUI runtime, use
  `QT_QPA_PLATFORM=offscreen` and never let a GUI launch block your session.

### TOOLING NOTES (these killed the previous session — heed them)

- **NEVER write scratch files, venvs, or servers under `/tmp`** — the sandbox rejects any
  file-edit outside the workspace, and every rejection / spurious tool error counts toward
  the consecutive-mistake limit that aborts you. Use a `tmp/` directory INSIDE the worktree
  (create it if needed) for any scratch artifacts.
- **Avoid brittle shell chains** that can return non-zero spuriously (e.g. `pkill -f`,
  `kill %1` when the job may already be gone, `python3 -m http.server` cleanup). If you must
  kill a background process, guard with `|| true` and never let a cleanup command's exit
  code count as a mistake.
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
`PYTHONPATH=$PWD/shared:$PWD/src:$PWD/services/src:$PWD/native/src /home/joe/Projects/airunnerdesktop/venv/bin/python -c 'import <module>'`
Run at least an import smoke of every module you change. If a gate cannot run in this
environment, state that explicitly in the commit message. Never validate against the main
checkout's code.
