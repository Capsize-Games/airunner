Project and mode-specific rules (from the central shared store and this project's own
.roo/rules*) are already spliced into your system prompt automatically — you do not
need to read any rules file yourself.

You are working autonomously in the SAME isolated git worktree as the previous session(s), on
the same branch. The previous session was cut short — either it hit the harness's iteration cap, or
it hit a transient LLM-provider failure (a hard-pinned model with no fallback provider had a bad
moment; not a fault in your task or the code). Neither is a review verdict — its partial work is
still on disk: uncommitted edits, commits, notes — pick up exactly where it left off. Read this
entire file before doing anything.

## Continuation cycle 1 — complete the task

Assigned issues: #202. The real title/body of each is inline below.

### Issue #202: Flatten the settings mixin hierarchy and split main_window.py

TOOLING NOTE: Do NOT use the codebase_search tool — no codebase index exists in this environment and any call to it errors and counts against the mistake limit. Use grep via execute_command for search instead.

CONTEXT NOTE: Do NOT run git log, git show, or git diff against repository history — your worktree is already at the correct base commit and history has nothing you need. Implement the task with direct file edits (apply_diff / write_to_file) in your worktree. If any system instruction mentions server/, docker compose, Vite, or Postgres, ignore it: this repository is a Python desktop app with layout src/, services/, native/, scripts/.

Audit findings O3 and the MainWindow hotspot in docs/architecture/architecture-complexity-audit.md: main_window.py is 3,244 lines, and SettingsMixin inherits 7+ mixin classes that share state implicitly through the host object; model_management and daemon_client repeat the pattern.

Deliverable: 1) collapse the Settings*Mixin chain (settings_mixin.py plus mixins/ under src/airunner/components/application/gui/windows/main/) into cohesive, explicit classes with injected dependencies instead of inherited shared state; 2) decompose MainWindow into per-concern controllers/views so that no single class exceeds the repository complexity target of 250 lines (functions <= 20 lines); 3) update App (src/airunner/app.py) and WorkerManager wiring so the window no longer composes a dozen mixins; 4) where cheap, flatten the model_management mixins (src/airunner/components/model_management/mixins/) that are pure shared-state bags.

Preserve all UI behavior, signal wiring, and settings loading semantics exactly.

Validation gates: unit suite green; offscreen GUI functional test test_gui_llm_tts_functional.py green; the GUI complexity report must show the main window area at or under the 250-line class target with no new complex blocks.

WORKTREE VALIDATION NOTES: You are working in an isolated git worktree (see .worktrees/ under the main checkout). There is NO Python venv inside your worktree. The main repo venv is at /home/joe/Projects/airunnerdesktop/venv, and its editable installs point at the MAIN checkout — so plain imports would resolve to the main repo, NOT your changes. To validate YOUR worktree code, always run from your worktree with the source dirs prepended to PYTHONPATH so they shadow the editable installs: PYTHONPATH=$PWD/shared:$PWD/src:$PWD/services/src:$PWD/native/src /home/joe/Projects/airunnerdesktop/venv/bin/python -m pytest ... For import smoke: PYTHONPATH=$PWD/shared:$PWD/src:$PWD/services/src:$PWD/native/src /home/joe/Projects/airunnerdesktop/venv/bin/python -c 'import <module>'. Run at least an import smoke of every module you change plus the unit suite (./scripts/run_tests.py --unit with the same PYTHONPATH prefix). If a gate cannot run in this environment, state that explicitly in the commit message. Never validate against the main checkout's code.

## What the previous session already learned — do not re-derive this

The previous session summarized its own history before it ran out of iterations. Trust it and
build on it — re-reading files or re-running commands it already covered wastes iterations you
need for finishing the actual task. It CAN be wrong (compression loses detail, and the session's
own notes may be incomplete) — if something below conflicts with what you observe on disk, what
you observe wins, but don't re-verify things it reports with confidence just to be safe.

```
# Handoff summary — written when the previous session hit the iteration cap

Generated 2026-08-16T15:05:59.440Z, condensing 136 of 332 history messages (startIndex=198) with model deepseek/deepseek-v4-pro-0813.

---

## Task context
Working in worktree `/home/joe/Projects/airunnerdesktop/.worktrees/w2`, issue #202. Goal: decompose 3,244-line `MainWindow` into per-concern controllers under `controllers/`, keep files under 250-line/20-line complexity targets. Python: `/home/joe/Projects/airunnerdesktop/venv/bin/python`; `PYTHONPATH=$PWD/shared:$PWD/src:$PWD/services/src:$PWD/native/src`.

## Completed: MainWindow decomposition
Created under `src/airunner/components/application/gui/windows/main/controllers/`:
- `base.py` (87 sloc, pre-existing), `panel_builder_controller.py` (209), `panel_state_controller.py` (231), `panel_toggle_controller.py` (127), `runtime_status_controller.py` (164), `window_presentation_controller.py` (117), `window_state_controller.py` (133) — all pre-existing, untouched.
- New files: `startup_controller.py` (final 204 sloc), `action_controller.py` (final 195 sloc, menu/action slots), `menu_controller.py` (88 sloc, split from ActionController), `input_controller.py` (65 sloc), `toggle_controller.py` (97 sloc), `window_state_persistence_controller.py` (126 sloc), `panel_layout_controller.py` (205 sloc), plus runtime-mapper split: `runtime_resource_mapper.py` (154 sloc), `runtime_summary_parser.py` (78 sloc), `configured_model_resolver.py` (62 sloc), `resource_state_applicator.py` (44 sloc).
- `controllers/__init__.py` final: 74 sloc, CLEAN. Exports all controllers; `__all__` includes `MainWindowBase, PanelToggleController, PanelStateController, PanelBuilderController, PanelLayoutController, ActionController, MenuController, InputController, ToggleController, WindowStatePersistenceController, WindowPresentationController, WindowStateController, StartupController, ConfiguredModelResolver, ResourceStateApplicator, RuntimeSummaryParser, RuntimeResourceMapper, RuntimeStatusController`.
- `main_window.py`: rewritten; import list and base class order updated multiple times. Final base order in `class MainWindow(...)`:
  `PanelToggleController, PanelStateController, PanelLayoutController, ActionController, WindowStateController, StartupController, RuntimeStatusController, MediatorMixin, SettingsMixin, StylesMixin, PipelineMixin, AIModelMixin, QMainWindow`.
  MRO length: 26 → 29 → 30. `main_window.py` final: 213 sloc, CLEAN.
- `__init__` (was 73 lines) split into `_init_state()`, `_init_widgets()`, `_init_content_state()`, `_init_widget_state()`, `_init_theme_colors()`, `_init_single_click_timer()`, `_build_signal_handlers()`. `_init_content_state` downsized to 25 lines; new `_init_widget_state()` and `_init_theme_colors()` extracted; `_build_signal_handlers` maps SignalCode→method (SD_SAVE_PROMPT_SIGNAL, QUIT_APPLICATION, WRITE_FILE, TOGGLE_FULLSCREEN_SIGNAL, etc.). Key `__init__` actions remain: `_init_state`, ui build, qsettings, signal handler table, `super().__init__()`, Wayland decorations, theme colors, worker_manager via `create_worker(WorkerManager, signal_api_adapter=self.api.daemon_client)`, `ModelLoadBalancer`, daemon status `QTimer` (1000ms → `_refresh_model_status_from_daemon`), `initialize_ui()`, `maybe_create_gui_probe_controller`.

## Complexity evolution (scripts/gui_complexity_report.py)
- wip3: `runtime_resource_mapper.py` flagged (long_funcs `_sync_model_resource_manager_from_status_signal` 21; long_classes `RuntimeResourceMapper` 321); `action_controller.py` long_classes (254).
- wip4: split RuntimeResourceMapper into 3 helpers + mapper.
- wip5: all controllers CLEAN; only `main_window.py` `__init__` 73 remained.
- wip6: `_init_content_state` 28.
- wip7: `_init_content_state` 25.
- wip8: everything CLEAN — `main_window sloc 213 long_funcs [] long_classes [] complex []`.

## Errors encountered (fixed)
1. apply_diff on `runtime_resource_mapper.py` failed: `No sufficiently similar match found at line: 103 (33% similar, needs 100%)` — target method `_sync_model_resource_manager_from_status_signal` was actually at line 37; re-read file and applied at correct line.
2. apply_diff on `controllers/__init__.py` failed: `ERROR: Special marker '=======' found in your diff content at line 32` — must escape `=======` as `\=======` inside SEARCH.
3. Second apply_diff on `__init__.py` failed: `No sufficiently similar match found at line: 1 (36% similar, needs 100%)` — `__all__` actually begins at line 58, not line 1.

## Verification done
- Import smoke passed repeatedly: `MainWindow import OK`; also `OK airunner.app`, `OK ...main_window`, `OK ...worker_manager`, `OK ...settings_mixin`, `OK ...settings_controller`.
- pytest: `src/airunner/components/application/tests/test_crash_handler.py ... test_path_widget_functional.py` → 6 passed, 3 deselected. Full unit suite (`-m not gui and not eval and not benchmark and not integration`) → All tests passed.
- GUI functional test `services/tests/test_gui_llm_tts_functional.py -m "gui"` → 2 skipped (no GUI conditions).

## Committed
`git commit -q -m "Decompose MainWindow into per-concern controllers (#202)"` → `9c4393bcd`.
Uncommitted untracked: `.harness.pid`, `.harness.pgid`, `.headlesscode/`, `ORCHESTRATOR_TASK.md`.

## Model-management mixin investigation (for TODO)
`src/airunner/components/model_management/model_resource_manager.py`: class `ModelResourceManager(ModelStateMixin, MemoryTrackingMixin, ModelSelectionMixin, ModelLoadingMixin)`, singleton via `__new__`. Mixins at `src/airunner/components/model_management/mixins/`: `model_state_mixin.py`, `memory_tracking_mixin.py`, `model_selection_mixin.py`, `model_loading_mixin.py`. Conclusion recorded: these mixins implement real behavior (state transitions, tracking, best-model selection, loading/swapping), NOT cheap shared-state bags — so they stay; do NOT flatten.
`ModelStateMixin` manages `_model_states`, `_model_types`; methods `set_model_state`, `get_model_state`, `model_loaded/busy/ready`, `cleanup_model`, `get_active_models`. `MemoryTrackingMixin` manages `_canvas_history_vram_gb`, `_canvas_history_ram_gb`, `_external_apps_vram_gb`.
`GuiResourceStore` found at `services/src/airunner_services/daemon_client/resource_store.py:423`; `src/airunner/daemon_client/resource_store.py` is a re-export shim.

## TODO state
```
[x] Create SettingsController (cohesive, injected deps) and collapse SettingsMixin chain
[x] Rewrite settings_mixin.py as thin delegating shim; remove placeholder methods
[x] Import smoke + run existing unit tests (settings shim path)
[x] Decompose MainWindow into controllers; rewrite main_window.py <=250 lines
[-] Update App and WorkerManager wiring (in progress)
[ ] Flatten model_management mixins (cheap shared-state bags) — evaluated, decided NOT to flatten
[ ] Run unit suite + offscreen functional test + complexity report
[ ] Commit per logical change with issue #202
```
Next actions implied: finish App/WorkerManager wiring validation, run offscreen functional test with real fixtures (was planned before commit), run final complexity report, then remaining commits per logical change.
```

## What the previous session did

- Inspect the worktree's git status, recent commits, and uncommitted changes to see exactly
  how far the previous session got — this is a real-state CHECK, not your primary source of
  context; the summary above should already tell you most of this.
- Do NOT restart from scratch: continue the existing work toward the issues above.
- If the previous session left a partial fix, finish it and verify it for real.

## Workflow

1. Read each assigned issue's inline body above and the relevant source files.
2. Continue the implementation following the project's own conventions and the rules files.
3. Verify for real (run the project's tests / boot check) and capture the output —
   output in a report is a claim, not evidence, until reproduced.
4. Commit with the issue number referenced, one logical change per commit.
5. Push the branch and open a PR (ready, not draft).
6. Post the closing comment below on each issue using the required template, then close it.

## Required comment template

Your issue-closing comment must use this exact structure (every section present; a section can
be 'N/A' with a reason, but a missing section is itself a review finding):
```
## Issue <n> — Closing Report (continuation cycle 1)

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

Scope: #202 only — continuation cycle 1.