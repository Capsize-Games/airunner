"""Contract tests for the plain-delegate backfill vectors surface (W2).

Mirrors the patterns in test_w1_backfill_surface.py: TestClient with
insecure no-auth, per-test cooldown clearing, tenant-key isolation,
plus sad (bad bounds) and bad (wrong types) inputs. The engine does
no FHE and no DB writes here — it returns plaintext vectors + cursor
metadata so the web side can encrypt locally.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from airunner_services.api import server as server_module
from airunner_services.api.routes import llm_backfill_routes as routes
from airunner_services.api.routes.llm_backfill_routes import (
    MAX_VECTORS_TEXTS,
    VectorsRequest,
)
from airunner_services.api.server import create_app
from airunner_services.llm.companion.embeddings import (
    EmbeddingModelIdentity,
)
from airunner_services.runtimes.local_embeddings import (
    LocalEmbeddingClient,
)

_DIMENSION = 1024


class _FakeLocalEmbedder:
    """Return caller-visible fixed vectors without loading a model."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.vectors = [
            [float(index)] * _DIMENSION for index in range(1, 65)
        ]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        return self.vectors[: len(texts)]

    def embed_query(self, text: str) -> list[float]:
        return self.vectors[0]


def _client(monkeypatch, embedder: Any | None = None):
    monkeypatch.setenv("AIRUNNER_API_KEY", "")
    monkeypatch.setenv("AIRUNNER_INSECURE_NO_AUTH", "1")
    app = create_app(
        allowed_origins=["http://localhost"], enable_cors=False
    )
    monkeypatch.setattr(
        server_module, "is_loopback_request", lambda _c: True
    )
    if embedder is not None:
        app.state.local_embedding_client = LocalEmbeddingClient(
            embedder,
            EmbeddingModelIdentity(
                model_id="intfloat/e5-large",
                revision="main",
                dimension=_DIMENSION,
            ),
        )
    routes._LAST_RUN.clear()
    return TestClient(app)


def test_vectors_post_happy(monkeypatch) -> None:
    """POST vectors returns plaintext vectors + cursor (happy)."""
    embedder = _FakeLocalEmbedder()
    client = _client(monkeypatch, embedder)
    resp = client.post(
        "/api/v1/llm/rag/backfill/vectors",
        json={
            "tenant_key": "test-tenant",
            "texts": ["one", "two"],
            "ids": [41, 42],
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "completed"
    assert data["vectors"] == embedder.vectors[:2]
    assert data["ids"] == [41, 42]
    assert data["cursor"] == 42
    assert data["total_embedded"] == 2
    assert data["tenant_key"] == "test-tenant"
    assert data["cooldown_active"] is False
    assert data["model"] == "intfloat/e5-large"
    assert embedder.calls == [["one", "two"]]


def test_vectors_without_ids_cursor_none(monkeypatch) -> None:
    """Omitted ids echo empty lists with a None cursor."""
    embedder = _FakeLocalEmbedder()
    client = _client(monkeypatch, embedder)
    resp = client.post(
        "/api/v1/llm/rag/backfill/vectors",
        json={"texts": ["only"]},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ids"] == []
    assert data["cursor"] is None
    assert data["tenant_key"] == "default"


def test_vectors_cooldown_same_tenant(monkeypatch) -> None:
    """Second call for one tenant hits the 60s cooldown (happy)."""
    embedder = _FakeLocalEmbedder()
    client = _client(monkeypatch, embedder)
    payload = {"tenant_key": "tenant-a", "texts": ["one"]}
    first = client.post("/api/v1/llm/rag/backfill/vectors", json=payload)
    assert first.status_code == 200
    assert first.json()["status"] == "completed"
    second = client.post(
        "/api/v1/llm/rag/backfill/vectors", json=payload
    )
    assert second.status_code == 200
    data = second.json()
    assert data["status"] == "cooldown"
    assert data["cooldown_active"] is True
    assert data["vectors"] == []
    assert data["total_embedded"] == 0


def test_vectors_tenant_isolation(monkeypatch) -> None:
    """Different tenant keys have independent cooldowns."""
    embedder = _FakeLocalEmbedder()
    client = _client(monkeypatch, embedder)
    ra = client.post(
        "/api/v1/llm/rag/backfill/vectors",
        json={"tenant_key": "tenant-a", "texts": ["one"]},
    )
    assert ra.status_code == 200
    rb = client.post(
        "/api/v1/llm/rag/backfill/vectors",
        json={"tenant_key": "tenant-b", "texts": ["one"]},
    )
    assert rb.status_code == 200
    assert rb.json()["status"] == "completed"
    assert rb.json()["tenant_key"] == "tenant-b"


def test_vectors_503_without_provider(monkeypatch) -> None:
    """No embedding provider is a 503, never a 500 (sad)."""
    monkeypatch.delenv("AIRUNNER_EMBED_ENDPOINT", raising=False)
    client = _client(monkeypatch, None)
    resp = client.post(
        "/api/v1/llm/rag/backfill/vectors",
        json={"texts": ["one"]},
    )
    assert resp.status_code == 503
    # A provider failure must not consume the cooldown, so a later
    # retry after the model loads is not blocked.
    assert routes._LAST_RUN == {}


def test_vectors_rejects_bad_batch_size() -> None:
    """Empty, oversized, blank, and oversized-text batches 422."""
    with pytest.raises(ValidationError):
        VectorsRequest(texts=[])
    with pytest.raises(ValidationError):
        VectorsRequest(texts=["x"] * (MAX_VECTORS_TEXTS + 1))
    with pytest.raises(ValidationError):
        VectorsRequest(texts=["   "])
    with pytest.raises(ValidationError):
        VectorsRequest(texts=["x" * 8193])


def test_vectors_rejects_mismatched_ids() -> None:
    """Cursor ids that do not match texts are a 422 (bad)."""
    with pytest.raises(ValidationError):
        VectorsRequest(texts=["one", "two"], ids=[1])


def test_vectors_post_rejects_bad_types(monkeypatch) -> None:
    """Wrong JSON shapes are a 422, never a 500 (bad)."""
    client = _client(monkeypatch, _FakeLocalEmbedder())
    resp = client.post(
        "/api/v1/llm/rag/backfill/vectors",
        json={"texts": "not-a-list"},
    )
    assert resp.status_code == 422
    resp = client.post(
        "/api/v1/llm/rag/backfill/vectors",
        json={"texts": [1, 2]},
    )
    assert resp.status_code == 422


def test_vectors_defaults() -> None:
    """Defaults keep prior callers working (additive)."""
    req = VectorsRequest(texts=["one"])
    assert req.tenant_key is None
    assert req.scope == "all"
    assert req.ids is None
