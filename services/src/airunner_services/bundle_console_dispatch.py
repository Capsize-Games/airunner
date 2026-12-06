"""Dispatch frozen console-script aliases without installing Python packages."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path


_ENTRY_POINTS = {
    "airunner-core": ("airunner_services.daemon", "main"),
    "airunner-daemon": ("airunner_services.daemon", "main"),
    "airunner-headless": ("airunner_services.bin.airunner_headless", "main"),
    "airunner-service": ("airunner_services.bin.airunner_service", "main"),
    "airunner-generate-migration": (
        "airunner_services.bin.generate_migration", "main"
    ),
    "airunner-hf-download": ("airunner_services.bin.airunner_hf_download", "main"),
    "airunner-civitai-download": (
        "airunner_services.bin.airunner_civitai_download", "main"
    ),
    "airunner-cleanup-llm-models": (
        "airunner_services.bin.cleanup_llm_models", "main"
    ),
    "airunner-docker-build": ("airunner_services.bin.docker_build", "main"),
    "airunner-docker-wrapper": ("airunner_services.bin.docker_wrapper", "main"),
    "airunner-generate-cert": ("airunner_services.bin.generate_cert", "main"),
    "airunner-mcp": ("airunner_services.mcp.server", "main"),
}

_WORKER_ENTRY_POINTS = {
    "tool": ("airunner_services.llm.core.tool_worker", "worker_main"),
    "math": ("airunner_services.llm.core.math_worker", "worker_main"),
}


def _parse_worker_mode(args: list[str]) -> str | None:
    """Return the worker mode requested by ``--worker``, or None."""
    for index, arg in enumerate(args):
        if arg == "--worker":
            if index + 1 >= len(args) or not args[index + 1]:
                raise SystemExit("missing AIRunner worker mode after --worker")
            return args[index + 1]
        if arg.startswith("--worker="):
            mode = arg.split("=", 1)[1]
            if not mode:
                raise SystemExit("missing AIRunner worker mode after --worker=")
            return mode
    return None


def main() -> object:
    """Run the entry point selected by worker flag or executable name."""
    worker_mode = _parse_worker_mode(sys.argv[1:])
    if worker_mode is not None:
        try:
            module_name, function_name = _WORKER_ENTRY_POINTS[worker_mode]
        except KeyError as exc:
            raise SystemExit(f"unknown AIRunner worker mode: {worker_mode}") from exc
        function = getattr(importlib.import_module(module_name), function_name)
        return function()

    executable = Path(sys.argv[0]).name
    try:
        module_name, function_name = _ENTRY_POINTS[executable]
    except KeyError as exc:
        raise SystemExit(f"unknown AIRunner console command: {executable}") from exc
    function = getattr(importlib.import_module(module_name), function_name)
    return function()
