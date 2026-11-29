"""Export the served OpenAPI spec as the v1 contract snapshot.

Builds the service app with ``create_app()`` (loopback, no
network listeners started) and writes ``app.openapi()`` to
``docs/api/openapi-v1.json``, stamped with the service
version and the airunner-common contract version.

Run inside an environment with the service dependencies
installed. Performs no I/O besides writing the snapshot::

    python scripts/export_openapi_contract.py

The snapshot is never hand-edited; regenerate it on every
contract change.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = REPO_ROOT / "docs" / "api" / "openapi-v1.json"


def build_snapshot() -> dict:
    """Return the OpenAPI document with version stamps."""
    from airunner_services.api.server import create_app
    from airunner_services.utils.application.get_version import (
        get_version,
    )

    app = create_app(
        allowed_origins=["http://localhost"],
        enable_cors=False,
    )
    spec = app.openapi()
    spec.setdefault("info", {}).update(
        {
            "x-airunner-service-version": get_version(),
            "x-airunner-contract": "v1",
        }
    )
    return spec


def main() -> int:
    """Write the snapshot; return a process exit code."""
    spec = build_snapshot()
    SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
    SNAPSHOT.write_text(json.dumps(spec, indent=2) + "\n")
    print(f"wrote {SNAPSHOT} ({len(spec.get('paths', {}))} paths)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
