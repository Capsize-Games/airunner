"""Consumer contract test for OpenAPI contract v1.

Fetches the served spec over a loopback client (docs are
404 to non-loopback callers by design) and asserts the v1
route table is present. Any route addition or removal must
update this test in the same change.

See ``docs/api/openapi-contract-v1.md``.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from airunner_services.api import server as server_module
from airunner_services.api.server import create_app


GET_ROUTES = (
    "/api/v1/health",
    "/api/v1/health/daemon",
    "/api/v1/daemon/status",
    "/api/v1/daemon/runtimes",
    "/api/v1/daemon/runtimes/{runtime_name}",
    "/api/v1/daemon/hardware",
    "/api/v1/daemon/geolocation/{zipcode}",
    "/api/v1/llm/models",
    "/api/v1/llm/local-inference",
    "/api/v1/llm/conversations",
    "/api/v1/llm/conversations/session",
    "/api/v1/llm/conversations/{conversation_id}/summary",
    "/api/v1/llm/rag/index/status",
    "/api/v1/llm/rag/backfill/status",
    "/api/v1/llm/tools/categories",
    "/api/v1/llm/checkpoint/load",
    "/api/v1/stt/models",
    "/api/v1/tts/models",
    "/api/v1/tts/voices",
    "/api/v1/art/models",
    "/api/v1/art/models/registry",
    "/api/v1/art/status/{job_id}",
    "/api/v1/art/result/{job_id}",
    "/api/v1/art/result/{job_id}/{index}",
    "/api/v1/art/bootstrap",
    "/api/v1/art/vram-estimate",
    "/api/v1/video/models",
    "/api/v1/video/status/{job_id}",
    "/api/v1/video/result/{job_id}",
    "/api/v1/catalog/bootstrap",
    "/api/v1/downloads/status/{job_id}",
    "/api/v1/world/status",
)

POST_ROUTES = (
    "/api/embed",
    "/api/embeddings",
    "/api/v1/llm/chat",
    "/api/v1/llm/completion",
    "/api/v1/llm/dialogue",
    "/api/v1/llm/tools/execute",
    "/api/v1/llm/tools/classify",
    "/api/v1/llm/tools/classify/train",
    "/api/v1/llm/tools/classify/evaluate",
    "/api/v1/llm/tools/classify/score",
    "/api/v1/llm/checkpoint/save",
    "/api/v1/llm/checkpoint/list",
    "/api/v1/llm/checkpoint/versions",
    "/api/v1/llm/checkpoint/messages/serialize",
    "/api/v1/llm/checkpoint/messages/deserialize",
    "/api/v1/llm/turns/accumulate",
    "/api/v1/llm/turns/retrieve",
    "/api/v1/world/tick",
    "/api/v1/world/schedule",
    "/api/v1/stream/pii",
    "/api/v1/llm/rag/backfill",
    "/api/v1/llm/rag/backfill/vectors",
    "/api/v1/llm/load",
    "/api/v1/llm/unload",
    "/api/v1/llm/conversations",
    "/api/v1/llm/conversations/select",
    "/api/v1/llm/rag/index",
    "/api/v1/llm/rag/index/cancel",
    "/api/v1/llm/rag/reindex",
    "/api/v1/state/{domain}/{model_name}",
    "/api/v1/persistence/{domain}/{model_name}",
    "/api/v1/stt/transcribe",
    "/api/v1/tts/synthesize",
    "/api/v1/art/generate",
    "/api/v1/art/remove-background",
    "/api/v1/art/png/validate",
    "/api/v1/art/components/{component}/load",
    "/api/v1/video/generate",
    "/api/v1/daemon/runtimes/{runtime_name}/load",
    "/api/v1/daemon/runtimes/{runtime_name}/unload",
    "/api/v1/daemon/runtimes/{runtime_name}/cancel",
    "/api/v1/install",
    "/api/v1/downloads/huggingface",
    "/api/v1/downloads/huggingface/file",
    "/api/v1/downloads/url",
    "/api/v1/downloads/nltk",
    "/api/v1/downloads/civitai/file",
    "/api/v1/downloads/civitai/info",
    "/api/v1/downloads/civitai/models",
    "/api/v1/downloads/civitai/model",
    "/api/v1/downloads/civitai/image",
)

DELETE_ROUTES = (
    "/api/v1/llm/conversations",
    "/api/v1/llm/conversations/{conversation_id}",
    "/api/v1/llm/checkpoint/{thread_id}",
    "/api/v1/art/cancel/{job_id}",
    "/api/v1/art/unload",
    "/api/v1/art/components/{component}/unload",
    "/api/v1/video/cancel/{job_id}",
    "/api/v1/downloads/cancel/{job_id}",
)

PUT_ROUTES = (
    "/api/v1/llm/conversations/{conversation_id}/messages",
    "/api/v1/llm/conversations/{conversation_id}/user-data",
)


def _spec(monkeypatch) -> dict:
    """Return the served OpenAPI document over loopback."""
    monkeypatch.setenv("AIRUNNER_API_KEY", "")
    monkeypatch.setenv("AIRUNNER_INSECURE_NO_AUTH", "1")
    client = TestClient(
        create_app(
            allowed_origins=["http://localhost"],
            enable_cors=False,
        )
    )
    monkeypatch.setattr(
        server_module, "is_loopback_request", lambda _c: True
    )
    response = client.get("/openapi.json")
    assert response.status_code == 200
    return response.json()


def test_openapi_contract_v1_get_routes_present(monkeypatch) -> None:
    """Every v1 GET path is served with a GET operation."""
    paths = _spec(monkeypatch)["paths"]
    for route in GET_ROUTES:
        assert route in paths, f"missing v1 path {route}"
        assert "get" in paths[route], f"missing GET {route}"


def test_openapi_contract_v1_post_routes_present(monkeypatch) -> None:
    """Every v1 POST path is served with a POST operation."""
    paths = _spec(monkeypatch)["paths"]
    for route in POST_ROUTES:
        assert route in paths, f"missing v1 path {route}"
        assert "post" in paths[route], f"missing POST {route}"


def test_openapi_contract_v1_delete_routes_present(
    monkeypatch,
) -> None:
    """Every v1 DELETE path is served with a DELETE operation."""
    paths = _spec(monkeypatch)["paths"]
    for route in DELETE_ROUTES:
        assert route in paths, f"missing v1 path {route}"
        assert "delete" in paths[route], f"missing DELETE {route}"


def test_openapi_contract_v1_put_routes_present(monkeypatch) -> None:
    """Every v1 PUT path is served with a PUT operation."""
    paths = _spec(monkeypatch)["paths"]
    for route in PUT_ROUTES:
        assert route in paths, f"missing v1 path {route}"
        assert "put" in paths[route], f"missing PUT {route}"


def test_openapi_contract_v1_websockets_not_in_snapshot(
    monkeypatch,
) -> None:
    """Stream sockets stay out of ``app.openapi()`` by design.

    FastAPI only documents HTTP operations, so the WS surface
    (``/api/v1/llm/stream``, ``/api/v1/stt/stream``,
    ``/api/v1/tts/ws``, ``/api/v1/events``) is pinned here as
    intentionally absent from the snapshot instead of looking
    like a missing route.
    """
    paths = _spec(monkeypatch)["paths"]
    for route in (
        "/api/v1/llm/stream",
        "/api/v1/stt/stream",
        "/api/v1/tts/ws",
        "/api/v1/events",
    ):
        assert route not in paths, f"WS leaked into snapshot {route}"


def test_openapi_contract_v1_health_reports_version(monkeypatch) -> None:
    """The health schema carries version and contract_version."""
    schemas = _spec(monkeypatch)["components"]["schemas"]
    required = schemas["HealthResponse"]["required"]
    assert "version" in required
    assert "contract_version" in required
