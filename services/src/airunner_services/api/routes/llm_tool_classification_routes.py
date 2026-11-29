"""Tool-classification routes (prompt -> seeded categories)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from .llm_contracts import (
    ToolClassifyRequest,
    ToolClassifyResponse,
)

router = APIRouter()

_SEEDED = frozenset({"system", "math", "research", "search"})

_KEYWORDS: dict[str, tuple[str, ...]] = {
    "math": (
        "math", "calculate", "calculation", "equation", "sum", "plus",
        "multiply", "divide", "minus", "algebra", "integral",
        "derivative", "geometry", "sqrt", "factorial", "percent",
    ),
    "research": (
        "research", "study", "studies", "analyze", "analyse", "analysis",
        "investigate", "investigation", "what is", "what are", "why is",
        "how does", "history", "summary", "summarize", "summarise",
        "review", "report", "paper", "article", "essay", "compare",
        "comparison", "evidence", "source", "sources",
    ),
    "search": (
        "search", "find", "lookup", "look up", "google", "web", "website",
        "url", "link", "news", "latest", "recent", "today", "price",
        "buy", "where is", "who is", "when is",
    ),
    "system": (
        "system", "setting", "settings", "config", "configuration",
        "password", "login", "log in", "account", "user", "permission",
        "deploy", "install", "update", "upgrade", "bug", "error",
        "debug", "help", "support", "reset", "restart", "shut",
    ),
}


def _seeded() -> list[str]:
    """Return the seeded cheap-stage categories, sorted."""
    return sorted(_SEEDED)


def classify_prompt(
    prompt: str,
    allowed: list[str] | None,
    max_categories: int,
) -> tuple[list[str], dict[str, float]]:
    """Classify one prompt into seeded categories (pure).

    Scores each seeded category by keyword substring hits in
    the lowercased prompt. A prompt with no hits falls back
    to ``system``. Unknown allowed entries are ignored.
    """
    if allowed is None:
        pool = set(_seeded())
    else:
        pool = {name for name in allowed if name in _SEEDED}
    if not pool:
        pool = set(_seeded())
    lowered = prompt.lower()
    scores: dict[str, float] = {}
    for name in sorted(pool):
        hits = sum(1 for kw in _KEYWORDS.get(name, ()) if kw in lowered)
        scores[name] = round(float(hits), 4)
    ranked = sorted(
        ((scores[name], name) for name in pool),
        key=lambda pair: (-pair[0], pair[1]),
    )
    chosen = [name for value, name in ranked if value > 0]
    if not chosen:
        scores["system"] = 1.0
        return ["system"], scores
    return chosen[: max(1, int(max_categories))], scores


@router.post(
    "/tools/classify",
    response_model=ToolClassifyResponse,
    response_model_exclude_none=True,
)
async def classify_tools(
    body: ToolClassifyRequest,
) -> ToolClassifyResponse:
    """Map one prompt to its tool categories (fast path).

    Additive surface so the fast-tool-classifier scaffold and
    the routing eval no longer need the fork classifier. No
    LLM call: deterministic keyword scoring over the seeded
    set shared with the tool-execution surface.
    """
    prompt = (body.prompt or "").strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="prompt required")
    categories, scores = classify_prompt(
        prompt, body.allowed_categories, int(body.max_categories)
    )
    primary = categories[0] if categories else None
    return ToolClassifyResponse(
        categories=categories,
        primary=primary,
        scores=scores,
        seeded_categories=_seeded(),
    )


__all__ = ["router"]
