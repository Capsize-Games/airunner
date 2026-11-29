"""Contract tests for TF-IDF train/evaluate/score (W2)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from airunner_services.api import server as server_module
from airunner_services.api.routes import (
    llm_tool_classifier_routes as clf_routes,
)
from airunner_services.api.routes.llm_contracts import (
    ToolClassifierTrainRequest,
)
from airunner_services.api.server import create_app

TRAIN = "/api/v1/llm/tools/classify/train"
EVAL = "/api/v1/llm/tools/classify/evaluate"
SCORE = "/api/v1/llm/tools/classify/score"

EXAMPLES = [
    {"prompt": "calculate eigenvalues matrix determinant",
     "categories": ["math"]},
    {"prompt": "solve quadratic equation polynomial",
     "categories": ["math"]},
    {"prompt": "schedule dentist appointment calendar reminder",
     "categories": ["system"]},
    {"prompt": "weather forecast rain temperature tomorrow",
     "categories": ["system"]},
    {"prompt": "remember conversation yesterday email inbox",
     "categories": ["recall"]},
    {"prompt": "what did we discuss last week transcript",
     "categories": ["recall"]},
    {"prompt": "hello how are you today", "categories": []},
    {"prompt": "tell me a funny joke story", "categories": []},
]


def _client(monkeypatch):
    monkeypatch.setenv("AIRUNNER_API_KEY", "")
    monkeypatch.setenv("AIRUNNER_INSECURE_NO_AUTH", "1")
    app = create_app(
        allowed_origins=["http://localhost"], enable_cors=False
    )
    monkeypatch.setattr(
        server_module, "is_loopback_request", lambda _c: True
    )
    clf_routes._clear_store()
    return TestClient(app)


def test_train_happy(monkeypatch) -> None:
    """Train returns metadata, vocab, and coefficients."""
    client = _client(monkeypatch)
    resp = client.post(
        TRAIN, json={"examples": EXAMPLES, "model_id": "tiny-1"}
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["model_id"] == "tiny-1"
    assert data["categories"] == ["math", "recall", "system"]
    assert data["num_examples"] == len(EXAMPLES)
    assert data["num_features"] > 0
    assert data["method"] == "tfidf-centroid"
    assert set(data["coefficients"]) == {"math", "recall", "system"}
    assert len(data["vocabulary"]) <= 2000
    assert set(data["idf"]) == set(data["vocabulary"])


def test_train_contract_defaults() -> None:
    """Defaults keep training bounded and additive."""
    req = ToolClassifierTrainRequest(examples=EXAMPLES)
    assert req.max_features == 2000
    assert req.model_id is None


def test_score_happy(monkeypatch) -> None:
    """Stored classifier scores a math prompt to math."""
    client = _client(monkeypatch)
    assert client.post(
        TRAIN, json={"examples": EXAMPLES, "model_id": "tiny-1"}
    ).status_code == 200
    resp = client.post(
        SCORE,
        json={"model_id": "tiny-1",
              "prompt": "calculate matrix determinant equation"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert "math" in data["categories"]
    assert data["primary"] == data["categories"][0]
    assert data["model_id"] == "tiny-1"
    assert "math" in data["trained_categories"]


def test_evaluate_happy(monkeypatch) -> None:
    """Evaluate on training data reports exact agreement."""
    client = _client(monkeypatch)
    assert client.post(
        TRAIN, json={"examples": EXAMPLES, "model_id": "tiny-1"}
    ).status_code == 200
    resp = client.post(
        EVAL,
        json={"model_id": "tiny-1", "examples": EXAMPLES},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["n_total"] == len(EXAMPLES)
    assert data["accuracy"] == 1.0
    assert data["n_agree"] == len(EXAMPLES)
    assert data["confusion"]["math"]["math"] == 2
    assert data["per_label"]["math"]["f1"] == 1.0


def test_train_rejects_empty_examples(monkeypatch) -> None:
    """Empty example list is a 422 (sad)."""
    client = _client(monkeypatch)
    resp = client.post(TRAIN, json={"examples": []})
    assert resp.status_code == 422


def test_train_rejects_blank_prompt(monkeypatch) -> None:
    """Blank prompt in training data is a 400/422 (bad)."""
    client = _client(monkeypatch)
    resp = client.post(
        TRAIN,
        json={"examples": [{"prompt": "   ", "categories": ["math"]}]},
    )
    assert resp.status_code in (400, 422)


def test_train_rejects_no_positive_labels(monkeypatch) -> None:
    """All-empty categories is a 400 (sad)."""
    client = _client(monkeypatch)
    rows = [
        {"prompt": "hello there friend", "categories": []},
        {"prompt": "good morning friend", "categories": []},
    ]
    resp = client.post(TRAIN, json={"examples": rows})
    assert resp.status_code == 400


def test_train_rejects_oversized_batch(monkeypatch) -> None:
    """501 examples exceed the bounded batch (bad)."""
    client = _client(monkeypatch)
    rows = EXAMPLES * 63
    rows = rows[:501]
    resp = client.post(TRAIN, json={"examples": rows})
    assert resp.status_code == 422


def test_score_rejects_empty_prompt(monkeypatch) -> None:
    """Whitespace score prompt is a 400/422 (sad)."""
    client = _client(monkeypatch)
    resp = client.post(
        SCORE, json={"model_id": "x", "prompt": "   "}
    )
    assert resp.status_code in (400, 422)


def test_score_rejects_overlong_prompt(monkeypatch) -> None:
    """Score prompt over 16k chars is a 422 (bad)."""
    client = _client(monkeypatch)
    resp = client.post(
        SCORE, json={"model_id": "x", "prompt": "x" * 16001}
    )
    assert resp.status_code == 422


def test_score_unknown_model_404(monkeypatch) -> None:
    """Unknown model id is a 404, never a 200 (sad)."""
    client = _client(monkeypatch)
    resp = client.post(
        SCORE, json={"model_id": "missing", "prompt": "hello"}
    )
    assert resp.status_code == 404


def test_score_unknown_allowed_ignored(monkeypatch) -> None:
    """Unknown allowed names fall back to trained pool."""
    client = _client(monkeypatch)
    assert client.post(
        TRAIN, json={"examples": EXAMPLES, "model_id": "tiny-1"}
    ).status_code == 200
    resp = client.post(
        SCORE,
        json={"model_id": "tiny-1",
              "prompt": "calculate matrix equation",
              "allowed_categories": ["unknown_cat", "math"]},
    )
    assert resp.status_code == 200
    assert resp.json()["categories"] == ["math"]


def test_evaluate_rejects_empty_examples(monkeypatch) -> None:
    """Evaluate with no held-out rows is a 422 (sad)."""
    client = _client(monkeypatch)
    resp = client.post(
        EVAL, json={"model_id": "tiny-1", "examples": []}
    )
    assert resp.status_code == 422


def test_evaluate_unknown_model_404(monkeypatch) -> None:
    """Evaluate with unknown model is a 404 (sad)."""
    client = _client(monkeypatch)
    resp = client.post(
        EVAL, json={"model_id": "missing", "examples": EXAMPLES}
    )
    assert resp.status_code == 404
