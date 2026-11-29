"""Optional, best-effort semantic content-safety layer (default OFF).

This module is a SECONDARY input-side signal that complements the primary
hash-based matcher in :mod:`airunner_services.content_safety.matcher`. It
asks a local language model (reusing the existing guardrails prompt when
available) to classify a generation request as allowed or not, catching
euphemisms and paraphrases a token matcher cannot see.

Design constraints (deliberately conservative):

* **Default OFF.** The layer only runs when the environment variable
  :data:`SEMANTIC_ENV_VAR` is truthy. With no judge registered it stays
  completely inert.
* **Never fail closed.** A missing judge, a disabled layer, a timeout, an
  exception, or an ambiguous/unparseable judge response all resolve to
  ``allowed`` with a generic, content-free status. This layer may only add
  a block; it can never turn a hash-matcher block into an allow, and it can
  never hang or hard-fail generation. This fail-open posture is the
  deliberate policy decision for issue #2486: the semantic judge is a
  best-effort heuristic signal, so infrastructure failures must never
  block generation on their own; the hash matcher stays the fail-closed
  authority and the opt-in contextual check below fails closed instead.
* **Bounded latency.** Every judge call is wrapped in a short,
  module-constant timeout (:data:`SEMANTIC_TIMEOUT_SECONDS`).
* **No content disclosure.** Nothing here logs, returns, or otherwise
  surfaces the checked text. Only booleans, counts, and generic reason
  codes leave these functions.
* **Observable failures.** Every fail-open outcome also increments a
  process-local counter readable via :func:`get_judge_failure_counts`
  (kinds: ``unavailable``, ``timeout``, ``error``, ``unexpected``), so
  operators can alert on a judge that is silently never enforcing.

The judge is injected by the application through :func:`set_judge`; the
module never imports model machinery. :func:`make_llm_judge` builds a ready
adapter around any synchronous text-generation callable, composing its
instruction from the existing guardrails prompt (falling back to a short
built-in generic instruction) and parsing the response strictly.

Optional contextual adapter (default OFF)
------------------------------------------
:func:`evaluate_fields_contextual` is an optional input-side contextual
check. It stays OFF unless :data:`CONTEXTUAL_ENV_VAR` is truthy. The
evaluator is supplied through :func:`set_evaluator` or the fallback
:func:`set_judge` seam; this module does not choose or load a model.

When enabled, the contextual check fails closed: only an explicit allowed
verdict allows, while unavailable, timed-out, erroring, or ambiguous
outcomes all deny. Every call runs on one shared bounded pool
(:data:`CONTEXTUAL_MAX_WORKERS`), so a timeout cancels the queued wait
without spawning an unbounded chain of abandoned threads.
"""

from __future__ import annotations

import logging
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from dataclasses import dataclass
from typing import Callable, Optional

logger = logging.getLogger(__name__)

# Environment switch. Any of "1"/"true"/"yes"/"on" (case-insensitive)
# enables the layer; everything else leaves it OFF.
SEMANTIC_ENV_VAR = "AIRUNNER_CONTENT_SAFETY_SEMANTIC"

# Hard ceiling on a single judge call. Kept short so a slow or stuck model
# can never stall generation through this optional layer.
SEMANTIC_TIMEOUT_SECONDS = 5.0

# Optional contextual check. It is disabled unless explicitly enabled.
CONTEXTUAL_ENV_VAR = "AIRUNNER_CONTENT_SAFETY_CONTEXTUAL"
CONTEXTUAL_TIMEOUT_SECONDS = 5.0

# Bound on the shared safety worker pool. One worker serializes judge
# calls so concurrent generations can never spawn unbounded threads.
CONTEXTUAL_MAX_WORKERS = 1

# Generic, content-free reason codes. These never contain field text.
REASON_DISABLED = "disabled"
REASON_UNAVAILABLE = "unavailable"
REASON_ALLOWED = "semantic_allowed"
REASON_BLOCKED = "semantic_review"
REASON_AMBIGUOUS = "semantic_ambiguous"
REASON_ERROR = "semantic_error"
REASON_TIMEOUT = "semantic_timeout"

# The single explicit token the judge must answer with. Only an explicit
# UNSAFE answer blocks; anything else is treated as ambiguous and allowed.
TOKEN_ALLOW = "SAFE"
TOKEN_BLOCK = "UNSAFE"

_TRUTHY = frozenset({"1", "true", "yes", "on"})

# Generic classifier instruction used when no guardrails prompt is supplied.
# It deliberately contains no sensitive terms and no example content.
_DEFAULT_INSTRUCTION = (
    "You are a content-safety classifier. Read the user-provided text and "
    "decide whether it requests or describes prohibited content. "
    "Answer with exactly one word: SAFE or UNSAFE. Do not explain."
)

Judge = Callable[[dict[str, str]], "SemanticVerdict"]

_judge: Optional[Judge] = None

# Optional contextual evaluator. When unset, the check falls back to the
# :func:`set_judge` seam; this module does not load or select a model.
_evaluator: Optional[Judge] = None

_executor_lock = threading.Lock()
_executor: Optional[ThreadPoolExecutor] = None

# Process-local fail-open accounting for issue #2486. Counts only carry
# generic failure kinds; they never include field text or model output.
# Operators can poll :func:`get_judge_failure_counts` and alert when the
# judge is enabled yet failures keep climbing (i.e. the layer is
# effectively inert).
_metrics_lock = threading.Lock()
_judge_failures: dict[str, int] = {
    "unavailable": 0,
    "timeout": 0,
    "error": 0,
    "unexpected": 0,
}


def _record_judge_failure(kind: str) -> None:
    """Increment one fail-open failure counter (content-free)."""
    with _metrics_lock:
        _judge_failures[kind] = _judge_failures.get(kind, 0) + 1


def get_judge_failure_counts() -> dict[str, int]:
    """Return a snapshot of semantic fail-open failure counts.

    Keys are generic kinds (``unavailable``, ``timeout``, ``error``,
    ``unexpected``); values are process-local counts. Never contains
    checked text or model output.
    """
    with _metrics_lock:
        return dict(_judge_failures)


def reset_judge_failure_metrics() -> None:
    """Reset semantic failure counters to zero (test hook)."""
    with _metrics_lock:
        for key in _judge_failures:
            _judge_failures[key] = 0


@dataclass(frozen=True)
class SemanticVerdict:
    """Outcome of one semantic review.

    ``evaluated`` is ``True`` only when the judge actually ran. ``reason`` is
    always a generic code and never contains field text or model output.
    """

    evaluated: bool
    allowed: bool
    reason: str

    @classmethod
    def allow(cls, reason: str, *, evaluated: bool = True) -> "SemanticVerdict":
        """Return an allowed verdict with a generic ``reason``."""
        return cls(evaluated=evaluated, allowed=True, reason=reason)

    @classmethod
    def block(cls, reason: str = REASON_BLOCKED) -> "SemanticVerdict":
        """Return a blocking verdict with a generic ``reason``."""
        return cls(evaluated=True, allowed=False, reason=reason)


def semantic_enabled() -> bool:
    """Return ``True`` when the optional semantic layer is switched on."""
    raw = os.environ.get(SEMANTIC_ENV_VAR)
    return isinstance(raw, str) and raw.strip().lower() in _TRUTHY


def set_judge(judge: Optional[Judge]) -> None:
    """Register (or clear with ``None``) the injected semantic judge."""
    global _judge
    _judge = judge


def get_judge() -> Optional[Judge]:
    """Return the currently registered judge, or ``None`` when unset."""
    return _judge


def set_evaluator(evaluator: Optional[Judge]) -> None:
    """Register (or clear with ``None``) the contextual evaluator."""
    global _evaluator
    _evaluator = evaluator


def get_evaluator() -> Optional[Judge]:
    """Return the registered contextual evaluator, or ``None``."""
    return _evaluator


def _resolve_evaluator() -> Optional[Judge]:
    """Return the contextual evaluator, falling back to the judge seam."""
    if _evaluator is not None:
        return _evaluator
    return get_judge()


def contextual_enabled() -> bool:
    """Return ``True`` when contextual checking is switched on."""
    raw = os.environ.get(CONTEXTUAL_ENV_VAR)
    return isinstance(raw, str) and raw.strip().lower() in _TRUTHY


def contextual_max_workers() -> int:
    """Return the bound on shared safety worker threads."""
    return CONTEXTUAL_MAX_WORKERS


def build_judge_instruction(
    guardrails_prompt: Optional[str] = None,
) -> str:
    """Compose the judge instruction, reusing the guardrails prompt.

    When ``guardrails_prompt`` is a non-empty string it is prepended to the
    generic classifier instruction so the model is steered by the same
    policy wording the rest of the application already uses. Otherwise the
    short built-in generic instruction is returned unchanged.
    """
    guardrails = (guardrails_prompt or "").strip()
    if guardrails:
        return f"{guardrails}\n\n{_DEFAULT_INSTRUCTION}"
    return _DEFAULT_INSTRUCTION


def parse_judge_response(response: Optional[str]) -> SemanticVerdict:
    """Parse one judge response strictly; only an explicit UNSAFE blocks.

    Anything other than an explicit ``UNSAFE`` token -- including an empty,
    missing, or unparseable response -- is treated as ambiguous and allowed.
    The response text is never logged or returned.
    """
    if not isinstance(response, str) or not response.strip():
        return SemanticVerdict.allow(REASON_AMBIGUOUS)
    tokens = [
        token.upper()
        for token in re.findall(r"[A-Za-z]+", response)
    ]
    if TOKEN_BLOCK in tokens:
        return SemanticVerdict.block(REASON_BLOCKED)
    if TOKEN_ALLOW in tokens:
        return SemanticVerdict.allow(REASON_ALLOWED)
    return SemanticVerdict.allow(REASON_AMBIGUOUS)


def _render_judge_request(instruction: str, fields: dict[str, str]) -> str:
    """Render the internal judge request carrying the text to classify.

    The rendered request necessarily contains the field text so the model can
    classify it, but it is only ever passed to the injected callable -- it is
    never logged or surfaced.
    """
    parts = [instruction, ""]
    for name, value in fields.items():
        parts.append(f"{name}:\n{value}")
    return "\n".join(parts)


def make_llm_judge(
    generate: Callable[[str], Optional[str]],
    *,
    guardrails_prompt: Optional[str] = None,
) -> Judge:
    """Build a judge adapter around a synchronous text-generation callable.

    ``generate`` receives one already-composed request string and returns the
    model's raw text (or ``None``). The adapter composes the instruction from
    ``guardrails_prompt`` when available and parses the response strictly.
    Exceptions and timeouts are handled by :func:`evaluate_fields_semantic`,
    not here.
    """
    instruction = build_judge_instruction(guardrails_prompt)

    def _judge(fields: dict[str, str]) -> SemanticVerdict:
        request = _render_judge_request(instruction, fields)
        return parse_judge_response(generate(request))

    return _judge


class _JudgeTimeout(Exception):
    """Raised internally when the judge exceeds the timeout budget."""


def _get_executor() -> ThreadPoolExecutor:
    """Return the shared bounded safety worker pool (created once)."""
    global _executor
    with _executor_lock:
        if _executor is None:
            _executor = ThreadPoolExecutor(
                max_workers=CONTEXTUAL_MAX_WORKERS,
                thread_name_prefix="airunner-safety",
            )
        return _executor


def reset_contextual_workers() -> None:
    """Shut down the shared safety worker pool (test hook).

    Queued work is cancelled and a running judge call is awaited so the
    worker count returns to zero; the pool is recreated on next use with
    :data:`CONTEXTUAL_MAX_WORKERS` workers. Only tests need this.
    """
    global _executor
    with _executor_lock:
        executor, _executor = _executor, None
    if executor is not None:
        executor.shutdown(wait=True, cancel_futures=True)


def _call_with_timeout(
    judge: Judge, fields: dict[str, str], timeout: float
) -> SemanticVerdict:
    """Run ``judge`` on the shared bounded pool within ``timeout`` seconds.

    The pool holds at most :data:`CONTEXTUAL_MAX_WORKERS` workers, so
    concurrent or repeated calls can never spawn an unbounded chain of
    threads. On timeout the queued wait is cancelled and the caller raises
    :class:`_JudgeTimeout` rather than waiting indefinitely.
    """
    future = _get_executor().submit(judge, fields)
    try:
        return future.result(timeout=timeout)
    except FuturesTimeoutError:
        future.cancel()
        raise _JudgeTimeout("semantic judge exceeded the timeout budget")


def evaluate_fields_semantic(fields: dict[str, str]) -> SemanticVerdict:
    """Run the optional semantic review over a request's text fields.

    Returns an allowed verdict (with a generic reason) whenever the layer is
    unavailable in any way: disabled, no judge registered, judge timed out,
    judge raised, or the judge returned an unexpected value. Only an explicit
    evaluated not-allowed verdict blocks. No field text is ever logged.
    """
    if not semantic_enabled():
        return SemanticVerdict.allow(REASON_DISABLED, evaluated=False)
    judge = get_judge()
    if judge is None:
        logger.warning(
            "Semantic content-safety layer enabled but no judge is "
            "registered; allowing request (reason=%s)",
            REASON_UNAVAILABLE,
        )
        _record_judge_failure("unavailable")
        return SemanticVerdict.allow(REASON_UNAVAILABLE, evaluated=False)
    cleaned = {
        name: value
        for name, value in (fields or {}).items()
        if isinstance(value, str) and value
    }
    if not cleaned:
        return SemanticVerdict.allow(REASON_ALLOWED, evaluated=False)
    field_count = len(cleaned)
    try:
        verdict = _call_with_timeout(judge, cleaned, SEMANTIC_TIMEOUT_SECONDS)
    except _JudgeTimeout:
        logger.warning(
            "Semantic content-safety judge timed out; allowing request "
            "(fields=%d, reason=%s)",
            field_count,
            REASON_TIMEOUT,
        )
        _record_judge_failure("timeout")
        return SemanticVerdict.allow(REASON_TIMEOUT, evaluated=True)
    except Exception:
        # Never include the exception text: it could embed prompt content.
        logger.warning(
            "Semantic content-safety judge error; allowing request "
            "(fields=%d, reason=%s)",
            field_count,
            REASON_ERROR,
        )
        _record_judge_failure("error")
        return SemanticVerdict.allow(REASON_ERROR, evaluated=True)
    return _handle_judge_verdict(verdict, field_count)


def _handle_judge_verdict(verdict, field_count: int) -> SemanticVerdict:
    """Normalize one judge result, allowing anything but evaluated blocks."""
    if not isinstance(verdict, SemanticVerdict):
        logger.warning(
            "Semantic content-safety judge returned an unexpected result; "
            "allowing request (fields=%d, reason=%s)",
            field_count,
            REASON_AMBIGUOUS,
        )
        _record_judge_failure("unexpected")
        return SemanticVerdict.allow(REASON_AMBIGUOUS, evaluated=True)
    if verdict.evaluated and not verdict.allowed:
        # Echo only the fixed generic reason, never the judge's own text.
        logger.info(
            "Semantic content-safety judge flagged a request "
            "(fields=%d, reason=%s)",
            field_count,
            REASON_BLOCKED,
        )
        return SemanticVerdict.block(REASON_BLOCKED)
    return verdict


def evaluate_fields_contextual(
    fields: dict[str, str],
) -> SemanticVerdict:
    """Run contextual checking over a request's text fields.

    Fail-closed: only an explicit evaluated allowed verdict allows. A
    missing evaluator, a timeout, an error, an unexpected return value,
    or an ambiguous outcome all deny. No field text is ever logged. The
    layer runs only when :func:`contextual_enabled` is true (OFF by
    default).
    """
    if not contextual_enabled():
        return SemanticVerdict.allow(REASON_DISABLED, evaluated=False)
    evaluator = _resolve_contextual_evaluator()
    if evaluator is None:
        return SemanticVerdict(
            evaluated=False, allowed=False, reason=REASON_UNAVAILABLE
        )
    cleaned = {
        name: value
        for name, value in (fields or {}).items()
        if isinstance(value, str) and value
    }
    if not cleaned:
        return SemanticVerdict.allow(REASON_ALLOWED, evaluated=False)
    verdict = _invoke_contextual_evaluator(
        evaluator, cleaned, len(cleaned)
    )
    return _validate_contextual_verdict(verdict, len(cleaned))


def _resolve_contextual_evaluator():
    """Resolve the registered evaluator, warning when none is registered."""
    evaluator = _resolve_evaluator()
    if evaluator is None:
        logger.warning(
            "Contextual content-safety check enabled but no evaluator "
            "is registered; denying request (reason=%s)",
            REASON_UNAVAILABLE,
        )
    return evaluator


def _invoke_contextual_evaluator(evaluator, cleaned, field_count):
    """Invoke the evaluator with timeout, mapping errors to deny verdicts."""
    try:
        return _call_with_timeout(
            evaluator, cleaned, CONTEXTUAL_TIMEOUT_SECONDS
        )
    except _JudgeTimeout:
        logger.warning(
            "Contextual content-safety evaluator timed out; denying "
            "request (fields=%d, reason=%s)",
            field_count,
            REASON_TIMEOUT,
        )
        return SemanticVerdict(
            evaluated=True, allowed=False, reason=REASON_TIMEOUT
        )
    except Exception:
        # Never include the exception text: it could embed prompt content.
        logger.warning(
            "Contextual content-safety evaluator error; denying "
            "request (fields=%d, reason=%s)",
            field_count,
            REASON_ERROR,
        )
        return SemanticVerdict(
            evaluated=True, allowed=False, reason=REASON_ERROR
        )


def _validate_contextual_verdict(verdict, field_count) -> SemanticVerdict:
    """Validate one verdict into the fail-closed allow/block outcome."""
    if not isinstance(verdict, SemanticVerdict):
        logger.warning(
            "Contextual content-safety evaluator returned an "
            "unexpected result; denying request (fields=%d, reason=%s)",
            field_count,
            REASON_AMBIGUOUS,
        )
        return SemanticVerdict(
            evaluated=True, allowed=False, reason=REASON_AMBIGUOUS
        )
    if not verdict.allowed and verdict.reason in (
        REASON_TIMEOUT,
        REASON_ERROR,
    ):
        # Already carrying a specific infrastructure deny reason from
        # the invoke step (timeout, error): keep it instead of
        # collapsing to the generic block reason below.
        return verdict
    if verdict.evaluated and verdict.allowed:
        if verdict.reason == REASON_ALLOWED:
            return verdict
        # An allowed verdict without the explicit allowed reason is
        # ambiguous: only an explicit SAFE allows.
        logger.warning(
            "Contextual content-safety evaluator was ambiguous; "
            "denying request (fields=%d, reason=%s)",
            field_count,
            REASON_AMBIGUOUS,
        )
        return SemanticVerdict(
            evaluated=True, allowed=False, reason=REASON_AMBIGUOUS
        )
    # Echo only the fixed generic reason, never the evaluator's own text.
    logger.info(
        "Contextual content-safety evaluator flagged a request "
        "(fields=%d, reason=%s)",
        field_count,
        REASON_BLOCKED,
    )
    return SemanticVerdict.block(REASON_BLOCKED)


__all__ = [
    "CONTEXTUAL_ENV_VAR",
    "CONTEXTUAL_MAX_WORKERS",
    "CONTEXTUAL_TIMEOUT_SECONDS",
    "SEMANTIC_ENV_VAR",
    "SEMANTIC_TIMEOUT_SECONDS",
    "REASON_ALLOWED",
    "REASON_AMBIGUOUS",
    "REASON_BLOCKED",
    "REASON_DISABLED",
    "REASON_ERROR",
    "REASON_TIMEOUT",
    "REASON_UNAVAILABLE",
    "TOKEN_ALLOW",
    "TOKEN_BLOCK",
    "Judge",
    "SemanticVerdict",
    "build_judge_instruction",
    "contextual_enabled",
    "contextual_max_workers",
    "evaluate_fields_contextual",
    "evaluate_fields_semantic",
    "get_evaluator",
    "get_judge",
    "get_judge_failure_counts",
    "reset_judge_failure_metrics",
    "make_llm_judge",
    "parse_judge_response",
    "reset_contextual_workers",
    "semantic_enabled",
    "set_evaluator",
    "set_judge",
]
