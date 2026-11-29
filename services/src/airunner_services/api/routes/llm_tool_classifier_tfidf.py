"""Pure-stdlib TF-IDF centroid for tool classification.

Trains one centroid per category (mean TF-IDF vector) and
scores prompts by cosine similarity. No sklearn, no pickle,
no I/O — all bounds live in the route contracts.
"""

from __future__ import annotations

import math
import re

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_COEF_KEEP = 100
_TOTAL_CHARS = 500_000


def normalize_categories(raw) -> tuple[str, ...]:
    """Lower, strip, drop none/blank, dedupe preserving order."""
    if not isinstance(raw, (list, tuple)):
        return ()
    names: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        name = item.strip().lower()
        if not name or name == "none":
            continue
        if name not in names:
            names.append(name)
    return tuple(names)


def tokenize(text: str) -> list[str]:
    """Return lowercase alphanumeric tokens of length >= 2."""
    tokens = _TOKEN_RE.findall((text or "").lower())
    return [tok for tok in tokens if len(tok) >= 2]


def _counts(tokens: list[str]) -> dict[str, int]:
    """Count token occurrences."""
    out: dict[str, int] = {}
    for tok in tokens:
        out[tok] = out.get(tok, 0) + 1
    return out


def build_vocabulary(
    token_lists: list[list[str]], max_features: int
) -> list[str]:
    """Return vocabulary ranked by document frequency."""
    df: dict[str, int] = {}
    for tokens in token_lists:
        for tok in set(tokens):
            df[tok] = df.get(tok, 0) + 1
    ranked = sorted(df, key=lambda t: (-df[t], t))
    return ranked[: max(1, int(max_features))]


def compute_idf(
    token_lists: list[list[str]], vocab: list[str]
) -> dict[str, float]:
    """Return smoothed inverse document frequency per term."""
    total = max(1, len(token_lists))
    df: dict[str, int] = {}
    for tokens in token_lists:
        for tok in set(tokens):
            df[tok] = df.get(tok, 0) + 1
    return {
        term: round(
            math.log(total + 1) - math.log(df.get(term, 0) + 1) + 1.0,
            4,
        )
        for term in vocab
    }


def vectorize(
    tokens: list[str], idf: dict[str, float]
) -> dict[str, float]:
    """Return sublinear TF multiplied by IDF weights."""
    counts = _counts(tokens)
    vec: dict[str, float] = {}
    for term, count in counts.items():
        if term not in idf:
            continue
        weight = (1.0 + math.log(count)) * idf[term]
        vec[term] = weight
    return vec


def fit_centroids(
    examples: list[tuple[str, tuple[str, ...]]],
    vocab: list[str],
    idf: dict[str, float],
    categories: list[str],
) -> dict[str, dict[str, float]]:
    """Return mean TF-IDF vector (centroid) per category."""
    sums: dict[str, dict[str, float]] = {c: {} for c in categories}
    counts: dict[str, int] = {c: 0 for c in categories}
    for prompt, cats in examples:
        vec = vectorize(tokenize(prompt), idf)
        for cat in cats:
            if cat not in sums:
                continue
            counts[cat] += 1
            target = sums[cat]
            for term, weight in vec.items():
                target[term] = target.get(term, 0.0) + weight
    out: dict[str, dict[str, float]] = {}
    for cat in categories:
        n = max(1, counts.get(cat, 0))
        mean = {
            term: round(weight / n, 4)
            for term, weight in sums.get(cat, {}).items()
            if weight > 0
        }
        ranked = sorted(mean, key=lambda t: (-mean[t], t))
        keep = set(ranked[:_COEF_KEEP])
        out[cat] = {t: mean[t] for t in ranked if t in keep}
    return out


def score_centroids(
    prompt: str,
    centroids: dict[str, dict[str, float]],
    idf: dict[str, float],
    allowed: list[str] | None,
) -> dict[str, float]:
    """Return cosine similarity per allowed category."""
    vec = vectorize(tokenize(prompt), idf)
    if not vec:
        return {c: 0.0 for c in _pool(centroids, allowed)}
    vec_norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
    scores: dict[str, float] = {}
    for cat in _pool(centroids, allowed):
        centroid = centroids.get(cat, {})
        dot = sum(vec.get(t, 0.0) * w for t, w in centroid.items())
        cent_norm = math.sqrt(sum(w * w for w in centroid.values())) or 1.0
        scores[cat] = round(dot / (vec_norm * cent_norm), 4)
    return scores


def _pool(
    centroids: dict[str, dict[str, float]],
    allowed: list[str] | None,
) -> list[str]:
    """Return candidate categories, filtered by allow list."""
    if allowed is None:
        return sorted(centroids)
    wanted = {str(c).strip().lower() for c in allowed}
    pool = sorted(c for c in centroids if c in wanted)
    return pool if pool else sorted(centroids)


def predict_categories(
    scores: dict[str, float],
    threshold: float,
    max_categories: int,
) -> list[str]:
    """Return categories at or above *threshold*, best first."""
    ranked = sorted(scores, key=lambda c: (-scores[c], c))
    picked = [c for c in ranked if scores[c] >= float(threshold)]
    return picked[: max(1, int(max_categories))]


def validate_training_chars(
    examples: list[tuple[str, tuple[str, ...]]],
) -> bool:
    """Return False when total prompt chars exceed the bound."""
    total = sum(len(prompt) for prompt, _ in examples)
    return total <= _TOTAL_CHARS


__all__ = [
    "build_vocabulary",
    "compute_idf",
    "fit_centroids",
    "normalize_categories",
    "predict_categories",
    "score_centroids",
    "tokenize",
    "validate_training_chars",
    "vectorize",
]
