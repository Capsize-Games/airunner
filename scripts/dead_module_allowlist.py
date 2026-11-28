"""Audited dead-module exceptions for scripts/check_dead_modules.py.

Every entry is a module nothing references -- no static import anywhere
in ``services/src``, ``services/tests`` or ``scripts``, no dotted-path
string registration, no bundle-spec mention. Each value explains what
the module is and what must happen to remove the entry: either the
module gets referenced again or it gets deleted. Never a wildcard, never
a count threshold (the same rule as
``scripts/import_boundary_allowlist.py``).

Owning issue: #2480. All entries below were audited against the real
tree; ``services/tests/test_dead_modules.py`` fails loudly on a stale
entry (file gone, or module referenced again) so fixed or resurrected
modules cannot linger here.
"""

from __future__ import annotations

# module -> why it is allowed to stay unreferenced (issue #2480).
ALLOWLIST: dict[str, str] = {
    # Spawned as ``sys.executable <this file>`` by file path, never
    # imported: services/src/airunner_services/llm/core/tool_worker_runner.py:109
    # (``worker = os.path.join(here, "tool_worker.py")``). Docstring
    # states the contract: run by the runner, never forked.
    "airunner_services.llm.core.tool_worker": (
        "#2480: live via subprocess file-path spawn, not via import; "
        "entry stays while the runner spawns it by path."
    ),
    # Confinement policy for the tool-worker subprocess, loaded
    # dynamically via tool_worker._load_sibling and exercised for real
    # by services/tests/test_release_w3_llm_sandbox.py
    # (pytest.importorskip + guard_tool_code calls); never imported
    # statically.
    "airunner_services.llm.core.tool_worker_confine": (
        "#2480: live via dynamic sibling load plus test coverage; entry "
        "stays until it is imported statically or removed."
    ),
}
