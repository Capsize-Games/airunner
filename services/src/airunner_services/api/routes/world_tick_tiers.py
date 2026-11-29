"""Dormancy tier gating for world-tick scheduling (pure, stdlib only).

Tier intervals follow the Living World architecture wiki doc:
active < 1 week absent (5 min), quiet < 3 months (6 hr), dormant
< 6 months (24 hr), frozen beyond that (never ticks). Times are
in seconds in a caller-owned tick clock so routes stay free of
wall-clock and database concerns.
"""

from __future__ import annotations

from typing import Optional

TIER_ACTIVE = "active"
TIER_QUIET = "quiet"
TIER_DORMANT = "dormant"
TIER_FROZEN = "frozen"

TIERS = (TIER_ACTIVE, TIER_QUIET, TIER_DORMANT, TIER_FROZEN)

_INTERVALS: dict[str, Optional[float]] = {
    TIER_ACTIVE: 300.0,
    TIER_QUIET: 21600.0,
    TIER_DORMANT: 86400.0,
    TIER_FROZEN: None,
}

_WEEK_SECONDS = 7 * 86400.0
_THREE_MONTH_SECONDS = 90 * 86400.0
_SIX_MONTH_SECONDS = 180 * 86400.0


def is_valid_tier(tier: str) -> bool:
    """Return True when the tier name is known."""
    return tier in _INTERVALS


def absence_seconds(
    last_seen_seconds: Optional[float], now_seconds: float
) -> float:
    """Return seconds since last activity (inf if never)."""
    if last_seen_seconds is None:
        return float("inf")
    return max(0.0, now_seconds - last_seen_seconds)


def resolve_tier(absence: float) -> str:
    """Return the dormancy tier for an absence in seconds."""
    if absence < _WEEK_SECONDS:
        return TIER_ACTIVE
    if absence < _THREE_MONTH_SECONDS:
        return TIER_QUIET
    if absence < _SIX_MONTH_SECONDS:
        return TIER_DORMANT
    return TIER_FROZEN


def tier_interval_seconds(tier: str) -> Optional[float]:
    """Return the tick interval for a tier (None means never)."""
    return _INTERVALS.get(tier)


def should_tick(
    last_tick_seconds: Optional[float],
    tier: str,
    now_seconds: float,
) -> bool:
    """Return True when the tier interval has elapsed."""
    interval = _INTERVALS.get(tier)
    if interval is None:
        return False
    if last_tick_seconds is None:
        return True
    return (now_seconds - last_tick_seconds) >= interval


def default_tick_seconds() -> float:
    """Return the default one-tick advance (active cadence)."""
    return 300.0
