"""Unit tests for the contextual safety extraction helpers.

_resolve_contextual_evaluator, _invoke_contextual_evaluator, and
_validate_contextual_verdict were extracted to keep
evaluate_fields_contextual within the long-function threshold.
These tests pin the evaluator resolution, the timeout/error deny
mapping, and the verdict validation rules.
"""

from unittest.mock import MagicMock

from airunner_services.content_safety.semantic import (
    _invoke_contextual_evaluator,
    _resolve_contextual_evaluator,
    _validate_contextual_verdict,
    SemanticVerdict,
    REASON_ALLOWED,
    REASON_AMBIGUOUS,
    REASON_BLOCKED,
    REASON_ERROR,
    REASON_TIMEOUT,
    REASON_UNAVAILABLE,
)


def test_resolve_returns_evaluator(monkeypatch):
    import airunner_services.content_safety.semantic as sem

    monkeypatch.setattr(sem, "_resolve_evaluator", lambda: "ev")
    assert _resolve_contextual_evaluator() == "ev"


def test_resolve_none_when_unavailable(monkeypatch):
    import airunner_services.content_safety.semantic as sem

    monkeypatch.setattr(sem, "_resolve_evaluator", lambda: None)
    assert _resolve_contextual_evaluator() is None


def test_invoke_timeout_maps_to_deny(monkeypatch):
    import airunner_services.content_safety.semantic as sem

    def _boom(evaluator, cleaned, timeout):
        raise sem._JudgeTimeout()

    monkeypatch.setattr(sem, "_call_with_timeout", _boom)
    out = _invoke_contextual_evaluator("ev", {"a": "x"}, 1)
    assert out.allowed is False
    assert out.reason == REASON_TIMEOUT


def test_invoke_error_maps_to_deny(monkeypatch):
    import airunner_services.content_safety.semantic as sem

    def _boom(evaluator, cleaned, timeout):
        raise RuntimeError("bad")

    monkeypatch.setattr(sem, "_call_with_timeout", _boom)
    out = _invoke_contextual_evaluator("ev", {"a": "x"}, 1)
    assert out.allowed is False
    assert out.reason == REASON_ERROR


def test_invoke_success_returns_verdict(monkeypatch):
    import airunner_services.content_safety.semantic as sem

    verdict = SemanticVerdict(evaluated=True, allowed=True, reason=REASON_ALLOWED)
    monkeypatch.setattr(
        sem, "_call_with_timeout", lambda e, c, t: verdict
    )
    assert _invoke_contextual_evaluator("ev", {"a": "x"}, 1) is verdict


def test_validate_allows_explicit_safe():
    verdict = SemanticVerdict(evaluated=True, allowed=True, reason=REASON_ALLOWED)
    assert _validate_contextual_verdict(verdict, 1) is verdict


def test_validate_ambiguous_when_reason_not_allowed():
    verdict = SemanticVerdict(evaluated=True, allowed=True, reason="custom")
    out = _validate_contextual_verdict(verdict, 1)
    assert out.allowed is False
    assert out.reason == REASON_AMBIGUOUS


def test_validate_non_verdict_denies():
    out = _validate_contextual_verdict({"bad": "shape"}, 1)
    assert out.allowed is False
    assert out.reason == REASON_AMBIGUOUS


def test_validate_blocked_when_not_allowed():
    verdict = SemanticVerdict(
        evaluated=True, allowed=False, reason=REASON_BLOCKED
    )
    out = _validate_contextual_verdict(verdict, 1)
    assert out.allowed is False
    assert out.reason == REASON_BLOCKED
