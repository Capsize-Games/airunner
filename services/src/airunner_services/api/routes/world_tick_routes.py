"""World-tick scheduling routes (tick/status/schedule, additive v1)."""

from __future__ import annotations

import threading
import uuid
from typing import Optional

from fastapi import APIRouter, HTTPException

from .llm_contracts import (
    WorldScheduleRequest,
    WorldScheduleResponse,
    WorldStatusResponse,
    WorldTickRequest,
    WorldTickResponse,
    WorldTickResultItem,
)
from .world_tick_tiers import (
    TIER_FROZEN,
    TIERS,
    default_tick_seconds,
    is_valid_tier,
    should_tick,
    tier_interval_seconds,
)

router = APIRouter()

_TICK = 0
_CLOCK_SECONDS = 0.0
_SCHEDULES: dict[str, dict] = {}
_LAST_TICK: dict[int, float] = {}
_LOCK = threading.Lock()
_MAX_SCHEDULES = 1000


def _clear_store() -> None:
    """Drop all tick state (test isolation)."""
    global _TICK, _CLOCK_SECONDS
    with _LOCK:
        _TICK = 0
        _CLOCK_SECONDS = 0.0
        _SCHEDULES.clear()
        _LAST_TICK.clear()


def _check_tier(tier: str) -> str:
    """Return the tier or 400 on an unknown name."""
    if not is_valid_tier(tier):
        raise HTTPException(status_code=400, detail="unknown tier")
    return tier


def _schedule_id(wanted: Optional[str], chatbot_id: int) -> str:
    """Return caller id or a derived stable id."""
    text = (wanted or "").strip()
    if text:
        return text
    return f"bot:{chatbot_id}"


@router.post(
    "/tick",
    response_model=WorldTickResponse,
    response_model_exclude_none=True,
)
async def tick_world(
    body: WorldTickRequest,
) -> WorldTickResponse:
    """Advance one tick; tick due bots per tier gating."""
    global _TICK, _CLOCK_SECONDS
    step = float(
        body.tick_seconds
        if body.tick_seconds is not None
        else default_tick_seconds()
    )
    results: list[WorldTickResultItem] = []
    with _LOCK:
        _TICK += 1
        _CLOCK_SECONDS += step
        for item in body.chatbots:
            tier = _check_tier(item.tier)
            last = _LAST_TICK.get(item.chatbot_id)
            due = should_tick(last, tier, _CLOCK_SECONDS)
            if due:
                _LAST_TICK[item.chatbot_id] = _CLOCK_SECONDS
            skipped = (
                None
                if due
                else ("frozen" if tier == TIER_FROZEN
                      else "interval_not_elapsed")
            )
            results.append(
                WorldTickResultItem(
                    chatbot_id=item.chatbot_id,
                    tier=tier,
                    ticked=due,
                    skipped_reason=skipped,
                )
            )
        return WorldTickResponse(
            tick=_TICK,
            clock_seconds=_CLOCK_SECONDS,
            num_bots=len(results),
            num_ticked=sum(1 for r in results if r.ticked),
            results=results,
        )


@router.get(
    "/status",
    response_model=WorldStatusResponse,
    response_model_exclude_none=True,
)
async def world_status() -> WorldStatusResponse:
    """Report the current tick count and per-tier schedule counts."""
    with _LOCK:
        tiers = {tier: 0 for tier in TIERS}
        for entry in _SCHEDULES.values():
            tiers[entry["tier"]] += 1
        return WorldStatusResponse(
            tick=_TICK,
            clock_seconds=_CLOCK_SECONDS,
            num_scheduled=len(_SCHEDULES),
            tiers=tiers,
            last_tick_by_bot={
                str(bot_id): ts for bot_id, ts in _LAST_TICK.items()
            },
        )


@router.post(
    "/schedule",
    response_model=WorldScheduleResponse,
    response_model_exclude_none=True,
)
async def schedule_world_update(
    body: WorldScheduleRequest,
) -> WorldScheduleResponse:
    """Register a scheduled update; re-registering replaces."""
    tier = _check_tier(body.tier)
    interval = (
        float(body.interval_seconds)
        if body.interval_seconds is not None
        else tier_interval_seconds(tier)
    )
    if interval is None:
        raise HTTPException(
            status_code=400, detail="frozen tier has no interval"
        )
    schedule_id = _schedule_id(body.schedule_id, body.chatbot_id)
    with _LOCK:
        if (
            schedule_id not in _SCHEDULES
            and len(_SCHEDULES) >= _MAX_SCHEDULES
        ):
            raise HTTPException(
                status_code=400, detail="schedule store full"
            )
        _SCHEDULES[schedule_id] = {
            "chatbot_id": body.chatbot_id,
            "tier": tier,
            "interval_seconds": interval,
        }
    return WorldScheduleResponse(
        schedule_id=schedule_id,
        chatbot_id=body.chatbot_id,
        tier=tier,
        interval_seconds=interval,
    )
