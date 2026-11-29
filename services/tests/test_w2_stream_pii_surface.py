"""Contract tests for the streaming PII restore surface (additive).

Ports the fork's ``StreamingRestorer`` semantics (bracket-balance
buffering, longest-first restore, unknown placeholders as-is) to
the ``POST /api/v1/stream/pii`` surface with stdlib only.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from airunner_services.api import server as server_module
from airunner_services.api.routes.llm_contracts import (
    StreamPiiRequest,
)
from airunner_services.api.server import create_app

PII = "/api/v1/stream/pii"


def _client(monkeypatch):
    monkeypatch.setenv("AIRUNNER_API_KEY", "")
    monkeypatch.setenv("AIRUNNER_INSECURE_NO_AUTH", "1")
    app = create_app(
        allowed_origins=["http://localhost"], enable_cors=False
    )
    monkeypatch.setattr(
        server_module, "is_loopback_request", lambda _c: True
    )
    return TestClient(app)


def test_restore_single_chunk_happy(monkeypatch) -> None:
    """A complete placeholder in one chunk is restored."""
    client = _client(monkeypatch)
    resp = client.post(
        PII,
        json={
            "chunks": ["Hello [PERSON_1], welcome!"],
            "vault": {"[PERSON_1]": "Alice"},
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert "".join(data["chunks"]) == "Hello Alice, welcome!"
    assert data["restored"] == 1


def test_restore_split_across_chunks_happy(monkeypatch) -> None:
    """A placeholder split across chunks is restored whole."""
    client = _client(monkeypatch)
    resp = client.post(
        PII,
        json={
            "chunks": ["Hello [PERS", "ON_1], welcome!"],
            "vault": {"[PERSON_1]": "Alice"},
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert "".join(data["chunks"]) == "Hello Alice, welcome!"
    assert data["restored"] == 1


def test_restore_split_inside_brackets_happy(monkeypatch) -> None:
    """A placeholder split mid-token inside brackets restores."""
    client = _client(monkeypatch)
    resp = client.post(
        PII,
        json={
            "chunks": ["Hello [PERSON", "_1], welcome!"],
            "vault": {"[PERSON_1]": "Alice"},
        },
    )
    assert resp.status_code == 200
    assert "".join(resp.json()["chunks"]) == "Hello Alice, welcome!"


def test_non_pii_passthrough_happy(monkeypatch) -> None:
    """Plain text chunks pass through with zero restores."""
    client = _client(monkeypatch)
    resp = client.post(
        PII,
        json={
            "chunks": ["Hello ", "world", "!"],
            "vault": {"[PERSON_1]": "Alice"},
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert "".join(data["chunks"]) == "Hello world!"
    assert data["restored"] == 0


def test_longest_placeholder_first_happy(monkeypatch) -> None:
    """[PERSON_10] restores ahead of [PERSON_1] prefix matches."""
    client = _client(monkeypatch)
    resp = client.post(
        PII,
        json={
            "chunks": ["First [PERSON_1] then [PERSON_10]"],
            "vault": {"[PERSON_1]": "Name01", "[PERSON_10]": "Name10"},
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert "".join(data["chunks"]) == "First Name01 then Name10"
    assert data["restored"] == 2


def test_literal_brackets_passthrough_happy(monkeypatch) -> None:
    """Non-placeholder brackets (arr[0]) are left untouched."""
    client = _client(monkeypatch)
    resp = client.post(
        PII,
        json={
            "chunks": ["Array access: arr[0] and arr[1]"],
            "vault": {"[PERSON_1]": "Alice"},
        },
    )
    assert resp.status_code == 200
    assert "".join(resp.json()["chunks"]) == (
        "Array access: arr[0] and arr[1]"
    )


def test_contract_defaults() -> None:
    """Defaults keep the request empty and bounded (noop)."""
    req = StreamPiiRequest()
    assert req.chunks == []
    assert req.vault == {}


def test_empty_chunks_noop(monkeypatch) -> None:
    """An empty chunk list restores nothing and succeeds."""
    client = _client(monkeypatch)
    resp = client.post(PII, json={"vault": {"[PERSON_1]": "Alice"}})
    assert resp.status_code == 200
    data = resp.json()
    assert data["chunks"] == []
    assert data["restored"] == 0


def test_empty_string_chunks_tolerated(monkeypatch) -> None:
    """Empty string chunks do not break the buffer."""
    client = _client(monkeypatch)
    resp = client.post(
        PII,
        json={
            "chunks": ["Hi ", "", "[PERSON_1]"],
            "vault": {"[PERSON_1]": "Alice"},
        },
    )
    assert resp.status_code == 200
    assert "".join(resp.json()["chunks"]) == "Hi Alice"


def test_unknown_placeholder_left_as_is(monkeypatch) -> None:
    """Placeholders outside the vault survive verbatim."""
    client = _client(monkeypatch)
    resp = client.post(
        PII,
        json={
            "chunks": ["Hello [UNKNOWN_99]"],
            "vault": {"[PERSON_1]": "Alice"},
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert "".join(data["chunks"]) == "Hello [UNKNOWN_99]"
    assert data["restored"] == 0


def test_unmatched_bracket_flushes_as_literal(monkeypatch) -> None:
    """A trailing unmatched bracket is stream-end literal text."""
    client = _client(monkeypatch)
    resp = client.post(
        PII,
        json={
            "chunks": ["see notes [draft"],
            "vault": {},
        },
    )
    assert resp.status_code == 200
    assert "".join(resp.json()["chunks"]) == "see notes [draft"


def test_non_string_chunk_422(monkeypatch) -> None:
    """A numeric chunk fails validation (bad input)."""
    client = _client(monkeypatch)
    resp = client.post(PII, json={"chunks": [123], "vault": {}})
    assert resp.status_code == 422


def test_null_chunk_422(monkeypatch) -> None:
    """A null chunk fails validation (bad input)."""
    client = _client(monkeypatch)
    resp = client.post(PII, json={"chunks": [None], "vault": {}})
    assert resp.status_code == 422


def test_oversized_chunk_422(monkeypatch) -> None:
    """A chunk over 8000 chars fails validation."""
    client = _client(monkeypatch)
    resp = client.post(
        PII, json={"chunks": ["x" * 8001], "vault": {}}
    )
    assert resp.status_code == 422


def test_too_many_chunks_422(monkeypatch) -> None:
    """More than 100 chunks fails validation."""
    client = _client(monkeypatch)
    resp = client.post(
        PII, json={"chunks": ["hi"] * 101, "vault": {}}
    )
    assert resp.status_code == 422


def test_empty_vault_key_422(monkeypatch) -> None:
    """An empty placeholder key fails validation."""
    client = _client(monkeypatch)
    resp = client.post(
        PII, json={"chunks": ["hi"], "vault": {"": "Alice"}}
    )
    assert resp.status_code == 422


def test_oversized_vault_value_422(monkeypatch) -> None:
    """A vault value over 1000 chars fails validation."""
    client = _client(monkeypatch)
    resp = client.post(
        PII,
        json={"chunks": ["hi"], "vault": {"[PERSON_1]": "x" * 1001}},
    )
    assert resp.status_code == 422
