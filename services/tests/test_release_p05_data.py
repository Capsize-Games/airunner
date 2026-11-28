"""P05 data payload, code collection, and sidecar tests.

Proves every spec data glob resolves, optional policy resources are
excluded from default collection, legal notices stage at bundle root, the
freeze recipe covers all runtime-loaded code, and spec sidecars match
the runtime settings. CPU-only.
"""

from __future__ import annotations

import ast
import importlib.util
import types
from pathlib import Path
from typing import Any

from test_release_p05_support import (
    REPO_ROOT,
    SERVICES_SRC,
    inspect_mod,
    module_exists,
    module_file,
    services_setup,
    spec,
)

__all__ = ["inspect_mod", "services_setup", "spec"]


def _module_string_literals(path: Path, prefix: str) -> set[str]:
    """Return string literals under prefix found anywhere in a file."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value.startswith(prefix)
    }


def _exports_table(path: Path, name: str) -> dict[str, str]:
    """Return a module-level {str: str} dict by literal evaluation."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == name
        ):
            value = ast.literal_eval(node.value)
            assert isinstance(value, dict)
            return dict(value)
    raise AssertionError(f"{name} not found in {path}")


def _resolve_runtime_calls() -> set[tuple[str, str]]:
    """Return (env, binary) pairs from resolve_runtime_executable calls."""
    found: set[tuple[str, str]] = set()
    for path in sorted((SERVICES_SRC / "runtimes").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "resolve_runtime_executable"
                and len(node.args) >= 2
                and all(isinstance(arg, ast.Constant) for arg in node.args[:2])
            ):
                found.add((str(node.args[0].value), str(node.args[1].value)))
    return found


def test_data_sources_resolve_in_checkout(spec: dict[str, Any]) -> None:
    """Required globs match real files; optional ones need not."""
    for entry in spec.get("data", []):
        matches = [
            path
            for path in sorted(REPO_ROOT.glob(str(entry["source"])))
            if path.is_file()
        ]
        if entry.get("required", True):
            assert matches, entry["source"]
        assert all(path.is_file() for path in matches)


def test_policy_resources_are_explicitly_optional(
    spec: dict[str, Any],
) -> None:
    """Applications opt into policy data; default assembly omits it."""
    policy_entries = [
        entry
        for entry in spec.get("data", [])
        if entry.get("content_policy")
    ]
    assert len(policy_entries) == 3
    assert all(entry.get("required") is False for entry in policy_entries)
    assert spec["code"].get("collect_data") == []


def test_policy_trust_store_is_opt_in(spec: dict[str, Any]) -> None:
    """The optional trust resource is available to configured applications."""
    entries = [
        entry for entry in spec.get("data", [])
        if entry.get("source") == (
            "services/src/airunner_services/content_safety/data/"
            "policy_trust_store.json"
        )
    ]
    assert len(entries) == 1
    assert entries[0].get("required") is False
    assert entries[0].get("content_policy") is True
    assert entries[0].get("dest") == "airunner_services/content_safety/data"


def test_legal_entries_cover_root_notices(spec: dict[str, Any]) -> None:
    staged = {
        Path(str(entry["source"])).name
        for entry in spec.get("data", [])
        if str(entry.get("stage")) == "root"
    }
    assert {
        "LICENSE",
        "NOTICE",
        "THIRD_PARTY_NOTICES.md",
        "libuv-LICENSE",
    } <= staged
    assert any(
        str(entry.get("source")) == "packaging/licenses/watchfiles-rust-crates/*"
        and str(entry.get("dest")) == "legal"
        for entry in spec.get("data", [])
    )


def _pinned_requirement_names() -> set[str]:
    """Return normalized dist names pinned in the active linux-release lock."""
    import re

    lock = (
        REPO_ROOT
        / "package"
        / "constraints-linux-nvidia-cu129-linux-release.txt"
    )
    names: set[str] = set()
    for line in lock.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^([A-Za-z0-9_.\-]+)==", line)
        if match:
            names.add(
                re.sub(r"[-_.]+", "-", match.group(1)).lower()
            )
    return names


def _assert_collect_parent_exists(
    parent: str,
    declared: set[str] | None = None,
) -> None:
    """Assert one collect parent resolves in the worktree or venv."""
    if parent.startswith("airunner_services."):
        package = module_file(parent).with_suffix("")
        assert (package / "__init__.py").is_file(), parent
        return
    # Third-party parents cover dynamic imports in pinned deps; the
    # toolchain venv must import them (typo/drift guard).
    try:
        found = importlib.util.find_spec(parent) is not None
    except ModuleNotFoundError:
        found = False
    if found:
        return
    # A light test venv may not have the heavy ML pins installed; fall
    # back to the pinned/declared dependency contracts (scipy arrives
    # transitively via scikit-learn, so the lock is the contract).
    import re

    # Import name differs from the distribution name for some pins.
    import_to_dist = {"sklearn": "scikit-learn"}
    top = re.sub(r"[-_.]+", "-", parent.split(".")[0]).lower()
    dist = import_to_dist.get(top, top)
    assert dist in _pinned_requirement_names() or (
        declared is not None and dist in declared
    ), parent


def _declared_requirement_names(services_setup: types.ModuleType) -> set[str]:
    """Return normalized requirement names declared by services setup."""
    import re

    from packaging.requirements import Requirement

    kwargs = services_setup.build_services_setup_kwargs(
        package_source_dir="src"
    )
    extras = services_setup.build_services_extras_require()
    requirements = list(kwargs["install_requires"])
    for group in extras.values():
        requirements.extend(group)
    return {
        re.sub(r"[-_.]+", "-", Requirement(raw).name).lower()
        for raw in requirements
    }


def test_hidden_imports_and_collect_parents_exist(
    spec: dict[str, Any],
    services_setup: types.ModuleType,
) -> None:
    import re

    declared = _declared_requirement_names(services_setup)
    for module in spec["code"].get("hidden_imports", []):
        name = str(module)
        if name.startswith("airunner_services."):
            assert module_exists(name), module
        else:
            # Third-party hidden imports (e.g. psycopg) are not
            # importable from a light test venv; their existence
            # contract is the declared requirement pin instead, so a
            # typo'd module name fails to match any requirement.
            assert re.sub(r"[-_.]+", "-", name).lower() in declared, module
    for parent in spec["code"].get("collect_submodules", []):
        _assert_collect_parent_exists(str(parent), declared)


def test_copy_metadata_names_are_version_lookup_packages(
    spec: dict[str, Any],
) -> None:
    """copy_metadata covers the importlib.metadata lookups (stdlib-only
    module import; reads the real PACKAGE_NAMES contract)."""
    from airunner_services.utils.application.get_version import (
        PACKAGE_NAMES,
    )

    # "triton" is also looked up at runtime (art/triton_runtime.py calls
    # metadata.distribution("triton")), so the frozen bundle must carry
    # its metadata too; it is not part of PACKAGE_NAMES version lookup.
    allowed = set(PACKAGE_NAMES) | {"triton"}
    assert set(spec["code"].get("copy_metadata", [])) <= allowed


def test_tool_registry_literals_are_collected(
    spec: dict[str, Any],
) -> None:
    """Every runtime-loaded tool module ships via hidden/collect (AST
    re-derivation of tool_registry.py's literal module names, so a newly
    admitted tool module fails here until the recipe covers it)."""
    literals = _module_string_literals(
        SERVICES_SRC / "llm" / "core" / "tool_registry.py",
        "airunner_services.",
    )
    assert len(literals) >= 17
    hidden = set(spec["code"].get("hidden_imports", []))
    parents = [str(p) + "." for p in spec["code"]["collect_submodules"]]
    for module in sorted(literals):
        assert module in hidden or module.startswith(tuple(parents)), module


def test_runtimes_lazy_exports_are_collected(
    spec: dict[str, Any],
) -> None:
    """The lazy _EXPORTS table resolves inside the frozen package."""
    exports = _exports_table(
        SERVICES_SRC / "runtimes" / "__init__.py", "_EXPORTS"
    )
    assert exports
    assert all(
        module.startswith("airunner_services.runtimes.")
        for module in exports.values()
    )
    assert "airunner_services.runtimes" in list(
        spec["code"]["collect_submodules"]
    )


def test_sidecar_names_match_runtime_settings(
    spec: dict[str, Any],
) -> None:
    """Spec sidecars equal the binaries the settings resolve (derived
    by AST from every resolve_runtime_executable call site)."""
    assert _resolve_runtime_calls()
    assert {
        (str(rt["env"]), str(rt["name"])) for rt in spec.get("runtime", [])
    } == _resolve_runtime_calls()


def test_spec_declares_services_only_scope(spec: dict[str, Any]) -> None:
    assert spec["qt"]["required"] is False
    assert spec["qt"]["qt_markers"]
