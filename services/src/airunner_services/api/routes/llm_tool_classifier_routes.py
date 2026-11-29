"""TF-IDF train/evaluate/score routes (additive v1)."""

from __future__ import annotations

import threading
import uuid
from collections import OrderedDict
from typing import Any, Optional

from fastapi import APIRouter, HTTPException

from .llm_contracts import (
    ToolClassifierEvaluateRequest,
    ToolClassifierEvaluateResponse,
    ToolClassifierScoreRequest,
    ToolClassifierScoreResponse,
    ToolClassifierTrainRequest,
    ToolClassifierTrainResponse,
)
from .llm_tool_classifier_tfidf import (
    build_vocabulary,
    compute_idf,
    fit_centroids,
    normalize_categories,
    predict_categories,
    score_centroids,
    tokenize,
    validate_training_chars,
)

router = APIRouter()

_MODELS: OrderedDict[str, dict[str, Any]] = OrderedDict()
_LOCK = threading.Lock()
_MAX_MODELS = 32


def _clear_store() -> None:
    """Drop stored classifier models (test isolation)."""
    with _LOCK:
        _MODELS.clear()


def _new_model_id(wanted: Optional[str]) -> str:
    """Return caller id or a fresh uuid."""
    text = (wanted or "").strip()
    return text if text else str(uuid.uuid4())


def _labels_of(examples) -> list[str]:
    """Return sorted labels observed in normalized examples."""
    seen: set[str] = set()
    for _prompt, cats in examples:
        seen.update(cats)
    return sorted(seen)


def _resolve_model(wanted):
    """Return (model_id, record); 404 when id unknown.

    An omitted id uses the most recently stored model.
    """
    wanted = (wanted or "").strip() or None
    with _LOCK:
        if wanted is not None:
            record = _MODELS.get(wanted)
            if record is None:
                raise HTTPException(
                    status_code=404, detail="model not found"
                )
            return wanted, record
        if not _MODELS:
            raise HTTPException(status_code=400, detail="no model trained")
        model_id = next(reversed(_MODELS))
        return model_id, _MODELS[model_id]


def _normalized(body) -> list[tuple[str, tuple[str, ...]]]:
    """Normalize request examples; 400 on blank prompts."""
    out: list[tuple[str, tuple[str, ...]]] = []
    for item in body.examples:
        prompt = (item.prompt or "").strip()
        if not prompt:
            raise HTTPException(status_code=400, detail="prompt required")
        cats = normalize_categories(item.categories)
        out.append((prompt, cats))
    if not validate_training_chars(out):
        raise HTTPException(
            status_code=400, detail="training data too large"
        )
    return out


@router.post(
    "/tools/classify/train",
    response_model=ToolClassifierTrainResponse,
    response_model_exclude_none=True,
)
async def train_classifier(
    body: ToolClassifierTrainRequest,
) -> ToolClassifierTrainResponse:
    """Fit TF-IDF centroids on labeled prompt->categories."""
    examples = _normalized(body)
    labels = _labels_of(examples)
    if not labels:
        raise HTTPException(status_code=400, detail="no positive labels")
    token_lists = [tokenize(prompt) for prompt, _ in examples]
    vocab = build_vocabulary(token_lists, int(body.max_features))
    if not vocab:
        raise HTTPException(status_code=400, detail="no usable tokens")
    idf = compute_idf(token_lists, vocab)
    centroids = fit_centroids(examples, vocab, idf, labels)
    model_id = _new_model_id(body.model_id)
    with _LOCK:
        _MODELS[model_id] = {
            "categories": labels,
            "vocabulary": vocab,
            "idf": idf,
            "centroids": centroids,
        }
        _MODELS.move_to_end(model_id)
        while len(_MODELS) > _MAX_MODELS:
            _MODELS.popitem(last=False)
    return ToolClassifierTrainResponse(
        model_id=model_id,
        categories=labels,
        vocabulary=vocab,
        idf=idf,
        coefficients=centroids,
        num_examples=len(examples),
        num_features=len(vocab),
    )


@router.post(
    "/tools/classify/score",
    response_model=ToolClassifierScoreResponse,
    response_model_exclude_none=True,
)
async def score_classifier(
    body: ToolClassifierScoreRequest,
) -> ToolClassifierScoreResponse:
    """Apply a stored classifier to one prompt."""
    prompt = (body.prompt or "").strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="prompt required")
    model_id, record = _resolve_model(body.model_id)
    scores = score_centroids(
        prompt, record["centroids"], record["idf"],
        body.allowed_categories,
    )
    categories = predict_categories(
        scores, float(body.threshold), int(body.max_categories)
    )
    primary = categories[0] if categories else None
    return ToolClassifierScoreResponse(
        categories=categories,
        primary=primary,
        scores=scores,
        model_id=model_id,
        trained_categories=list(record["categories"]),
    )


@router.post(
    "/tools/classify/evaluate",
    response_model=ToolClassifierEvaluateResponse,
    response_model_exclude_none=True,
)
async def evaluate_classifier(
    body: ToolClassifierEvaluateRequest,
) -> ToolClassifierEvaluateResponse:
    """Score a stored classifier on held-out examples."""
    model_id, record = _resolve_model(body.model_id)
    examples = _normalized(body)
    return _evaluate(model_id, record, examples, body)


def _evaluate(model_id, record, examples, body):
    """Compute accuracy, confusion, and per-label scores."""
    threshold = float(body.threshold)
    n_agree = 0
    confusion: dict[str, dict[str, int]] = {}
    counts: dict[str, dict[str, int]] = {}
    mismatches: list[dict[str, Any]] = []
    for prompt, expected in examples:
        predicted = _predict(record, prompt, threshold)
        if set(predicted) == set(expected):
            n_agree += 1
        elif len(mismatches) < int(body.max_mismatches):
            mismatches.append(
                {"prompt": prompt[:200], "expected": sorted(expected),
                 "predicted": sorted(predicted)}
            )
        _tally(confusion, counts, expected, predicted)
    return _report(
        model_id, examples, n_agree, confusion, counts, mismatches
    )


def _predict(record, prompt, threshold) -> tuple[str, ...]:
    """Return predicted categories for one prompt."""
    scores = score_centroids(
        prompt, record["centroids"], record["idf"], None
    )
    return tuple(predict_categories(scores, threshold, 8))


def _tally(confusion, counts, expected, predicted) -> None:
    """Update confusion (primary) and per-label counts."""
    actual = expected[0] if expected else "none"
    guess = predicted[0] if predicted else "none"
    row = confusion.setdefault(actual, {})
    row[guess] = row.get(guess, 0) + 1
    for label in set(expected) | set(predicted):
        slot = counts.setdefault(label, {"a": 0, "p": 0, "e": 0})
        hit = label in set(expected) & set(predicted)
        slot["p"] += int(label in set(predicted))
        slot["e"] += int(label in set(expected))
        slot["a"] += int(hit)


def _report(model_id, examples, n_agree, confusion, counts, mismatches):
    """Build the evaluate response from tallies."""
    total = len(examples)
    per_label: dict[str, dict[str, float]] = {}
    for label in sorted(counts):
        slot = counts[label]
        prec = slot["a"] / slot["p"] if slot["p"] else 0.0
        rec = slot["a"] / slot["e"] if slot["e"] else 0.0
        f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
        per_label[label] = {
            "precision": round(prec, 4),
            "recall": round(rec, 4),
            "f1": round(f1, 4),
            "n_expected": float(slot["e"]),
            "n_predicted": float(slot["p"]),
        }
    accuracy = (n_agree / total) if total else 0.0
    return ToolClassifierEvaluateResponse(
        model_id=model_id, n_total=total, n_agree=n_agree,
        accuracy=round(accuracy, 4), confusion=confusion,
        per_label=per_label, mismatches=mismatches,
    )


__all__ = ["router"]
