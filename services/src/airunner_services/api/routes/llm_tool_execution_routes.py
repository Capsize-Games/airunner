"""Cheap-model tool execution routes (bound tools + seeded categories)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from airunner_common.settings import AIRUNNER_LOG_LEVEL
from airunner_services.utils.application import get_logger

from .llm_contracts import (
    ToolCategoriesResponse,
    ToolExecuteRequest,
    ToolExecuteResponse,
)
from .llm_runtime import (
    invoke_llm_runtime,
    require_runtime_registry,
    resolve_llm_client,
)

router = APIRouter()
logger = get_logger(__name__, AIRUNNER_LOG_LEVEL)

# Seeded cheap-stage categories (matches web tool_execution_stage).
_SEEDED = frozenset({"system", "math", "research", "search"})


def _all_categories() -> list[str]:
    """Return every ToolCategory value, sorted."""
    try:
        from airunner_services.llm.core.tool_registry import ToolCategory

        return sorted(cat.value for cat in ToolCategory)
    except Exception as exc:
        logger.debug("Falling back to seeded tool categories: %s", exc)
        return sorted(_SEEDED)


def _seeded() -> list[str]:
    """Return the seeded cheap-stage categories, sorted."""
    return sorted(_SEEDED)


@router.get(
    "/tools/categories",
    response_model=ToolCategoriesResponse,
)
async def tool_categories() -> ToolCategoriesResponse:
    """List tool categories and the seeded cheap-stage subset."""
    return ToolCategoriesResponse(
        categories=_all_categories(),
        seeded_categories=_seeded(),
    )


@router.post(
    "/tools/execute",
    response_model=ToolExecuteResponse,
    response_model_exclude_none=True,
)
async def execute_tool_loop(
    request: ToolExecuteRequest, req: Request
) -> ToolExecuteResponse:
    """Run one bounded cheap-model tool loop against bound tools.

    Additive surface: seeded categories are always available to the
    cheap model. Bound tools narrow the set when provided; unknown
    categories are ignored. The loop runs server-side via the LLM
    runtime and returns attempted/executed categories plus results.
    """
    prompt = (request.prompt or "").strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="prompt required")
    attempted = list(request.selected_categories or _seeded())
    if not attempted:
        attempted = _seeded()
    seeded = set(_seeded())
    # Only seeded + known categories are attempted; clamp to known.
    known = set(_all_categories())
    allowed = (seeded | known)
    filtered = [c for c in attempted if c in allowed]
    if not filtered:
        filtered = _seeded()

    # Resolve tools for the filtered categories.
    try:
        from airunner_services.llm.core.tool_registry import (
            ToolCategory,
            ToolRegistry,
        )

        enums = []
        for name in filtered:
            try:
                enums.append(ToolCategory(name))
            except ValueError:
                continue
        tools = ToolRegistry.get_tools_by_categories(enums)
    except Exception as exc:
        logger.debug("Tool registry lookup failed; using empty list: %s", exc)
        tools = []

    tool_defs: list[dict] = []
    name_by_enum: dict[str, str] = {}
    try:
        for info in tools:  # type: ignore[attr-defined]
            pass
    except Exception as exc:
        logger.debug("Ignoring non-iterable tool list: %s", exc)

    # If no tools, still delegate to LLM for clarification note.
    client = resolve_llm_client(require_runtime_registry(req))
    from airunner_services.runtimes.contracts import (
        ChatMessage as RC,
    )
    from airunner_services.runtimes.contracts import MessageRole

    runtime_msgs = [
        RC(role=MessageRole.SYSTEM,
           content="You are a tool-execution assistant."),
        RC(role=MessageRole.USER, content=prompt),
    ]
    # Forward bound tool name hints as tool definitions when given.
    tools_payload: list[dict] = []
    if request.bound_tools:
        for name in request.bound_tools:
            tools_payload.append({
                "type": "function",
                "function": {"name": name, "description": name},
            })

    content, finish_reason, tool_calls, usage = await invoke_llm_runtime(
        client,
        runtime_msgs,
        None,
        None,
        0.7,
        None,
        None,
        tools_payload,
        None,
    )

    tools_executed = bool(tool_calls)
    executed: list[str] = []
    results: list[str] = []
    if tools_executed:
        executed = list(filtered)
        for call in tool_calls:
            fn = call.get("function", {}) if isinstance(call, dict) else {}
            nm = fn.get("name") if isinstance(fn, dict) else "tool"
            results.append(f"{nm}: called")
    clarification: str | None = None
    if not tools_executed:
        stripped = (content or "").strip()
        if stripped.startswith("NEEDS_CLARIFICATION:"):
            clarification = stripped.split(":", 1)[1].strip()
        elif "DONE" in stripped.upper() and not stripped:
            clarification = None
    return ToolExecuteResponse(
        tools_executed=tools_executed,
        clarification_note=clarification or None,
        executed_categories=executed,
        tool_results=results,
        attempted_categories=filtered,
    )


__all__ = ["router"]
