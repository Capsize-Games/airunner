"""Unit tests for the owned-stream extraction helpers.

_register_owned_request, _build_send_stream, _build_watch_connection,
_supervise_owned_stream, and _teardown_owned_stream were extracted
to keep stream_owned_request within the long-function threshold.
These tests pin the registration gate and the teardown release.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from airunner_services.api.routes.llm_request_registry import (
    _register_owned_request,
    _teardown_owned_stream,
)


def _ws():
    return SimpleNamespace(send_json=AsyncMock(return_value=None), app=None)


def test_register_success_sends_no_error():
    ws = _ws()
    registry = MagicMock()
    registry.register.return_value = True
    assert asyncio.run(
        _register_owned_request(ws, registry, "r1", "owner", MagicMock())
    ) is True
    ws.send_json.assert_not_called()


def test_register_rejection_sends_unavailable():
    ws = _ws()
    registry = MagicMock()
    registry.register.return_value = False
    assert asyncio.run(
        _register_owned_request(ws, registry, "r1", "owner", MagicMock())
    ) is False
    ws.send_json.assert_called_once()
    frame = ws.send_json.call_args[0][0]
    assert frame["code"] == "request_id_unavailable"
    assert frame["done"] is True


def test_teardown_releases_registry():
    registry = MagicMock()
    client = MagicMock()
    client.cancel = MagicMock()

    async def _run():
        receive_task = asyncio.ensure_future(asyncio.sleep(0))
        stream_task = asyncio.ensure_future(asyncio.sleep(0))
        await _teardown_owned_stream(
            registry, client, "r1", "owner", receive_task, stream_task, True
        )

    asyncio.run(_run())
    registry.release.assert_called_once_with("r1", "owner")
    client.cancel.assert_not_called()


def test_teardown_cancels_upstream_when_not_terminal():
    registry = MagicMock()
    client = MagicMock()

    async def _run():
        receive_task = asyncio.ensure_future(asyncio.sleep(0))
        stream_task = asyncio.ensure_future(asyncio.sleep(0))
        await _teardown_owned_stream(
            registry, client, "r1", "owner", receive_task, stream_task, False
        )

    asyncio.run(_run())
    client.cancel.assert_called_once_with("r1")
    registry.release.assert_called_once_with("r1", "owner")
