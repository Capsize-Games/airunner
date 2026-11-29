"""Unit tests for the request snapshot extraction helper.

_begin_request_snapshot was extracted to keep
_handle_request_with_chatbot_snapshot within the long-function
threshold. These tests pin the begin-on-change and missing-id
warning behaviors.
"""

from unittest.mock import MagicMock

from airunner_services.llm.managers.mixins.request_handling_mixin import (
    RequestHandlingMixin,
)


def _make_obj(current="old"):
    obj = RequestHandlingMixin.__new__(RequestHandlingMixin)
    obj.logger = MagicMock()
    obj._current_request_id = current
    obj.begin_request = MagicMock()
    return obj


def test_begin_calls_when_changed():
    obj = _make_obj(current="old")
    assert obj._begin_request_snapshot({"request_id": "new"}) == "new"
    obj.begin_request.assert_called_once_with("new")


def test_begin_skips_when_unchanged():
    obj = _make_obj(current="r1")
    assert obj._begin_request_snapshot({"request_id": "r1"}) == "r1"
    obj.begin_request.assert_not_called()


def test_begin_missing_id_warns():
    obj = _make_obj(current="r1")
    assert obj._begin_request_snapshot({}) is None
    obj.logger.warning.assert_called_once()
