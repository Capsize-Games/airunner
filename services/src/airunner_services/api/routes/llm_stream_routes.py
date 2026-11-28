"""Websocket streaming routes for runtime-backed LLM endpoints."""

from __future__ import annotations

import itertools

from fastapi import (
    APIRouter,
    HTTPException,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from pydantic import ValidationError

from airunner_common.settings import AIRUNNER_LOG_LEVEL
from airunner_services.utils.application import get_logger

from .llm_chat_envelope import is_client_chat, stream_client_chat
from .llm_contracts import (
    LLMStreamValidationError,
    WebSocketRateLimiter,
    default_connection_rate_limit_max_requests,
    default_rate_limit_max_requests,
    default_rate_limit_window_seconds,
    hash_principal,
    parse_stream_message,
)
from .llm_runtime import (
    require_websocket_runtime_registry,
    resolve_llm_client,
    websocket_chunk,
    websocket_envelope,
)
from .llm_request_registry import (
    receive_json_or_pending,
    resolve_request_id,
    stream_owned_request,
    websocket_owner,
)

router = APIRouter()
logger = get_logger(__name__, AIRUNNER_LOG_LEVEL)

# Two-tier admission: the credential-keyed global limiter survives a
# client's reconnect (a fresh WebSocket per connection must not reset
# the caller's budget), while the per-connection limiter stops one
# abusive local client from burning the shared loopback budget for
# every local client — loopback callers are indistinguishable (#2425).
_rate_limiter = WebSocketRateLimiter(
    max_requests=default_rate_limit_max_requests(),
    window_seconds=default_rate_limit_window_seconds(),
)
_connection_rate_limiter = WebSocketRateLimiter(
    max_requests=default_connection_rate_limit_max_requests(),
    window_seconds=default_rate_limit_window_seconds(),
)


def _resolve_principal(websocket: WebSocket) -> str:
    """Return a stable id for the caller authenticate_connection() admitted.

    Derived from whichever credential actually gated this connection, so
    the same credential always yields the same principal across
    reconnects without duplicating server.py's auth branching here.
    """
    state = websocket.app.state
    if getattr(state, "require_api_key", False):
        return hash_principal("api_key", getattr(state, "api_key", ""))
    if getattr(state, "insecure_no_auth", False):
        client = getattr(websocket, "client", None)
        host = getattr(client, "host", "") if client else "unknown"
        return hash_principal("insecure", host)
    from airunner_services.api.loopback_token import (
        get_or_create_loopback_token,
    )

    return hash_principal("loopback", get_or_create_loopback_token())


_connection_ids = itertools.count(1)


def _resolve_connection_principal(websocket: WebSocket) -> str:
    """Return the id gating one connection's smaller message budget.

    Loopback (and insecure-mode) callers share one credential across
    every local process, so the budget key must be per-connection
    there; with API-key auth the credential itself is the key (#2425).
    Called once per connection after accept(): each call mints a fresh
    id rather than reusing ``id(websocket)``, whose address can be
    recycled after a closed connection is garbage-collected.
    """
    state = websocket.app.state
    if getattr(state, "require_api_key", False):
        return _resolve_principal(websocket)
    return f"conn:{next(_connection_ids)}"


def _websocket_auth_error(websocket: WebSocket) -> bool:
    """Return True when the socket fails the API-key/loopback/origin policy.

    Applied before ``accept()`` and before any runtime resolution so an
    unauthenticated or unapproved-Origin caller never reaches the LLM
    runtime, matching the HTTP API's existing auth policy. Delegates to
    the shared helper so every socket enforces one implementation.
    """
    # Imported lazily: server.py's module-level route imports transitively
    # import this file, so a top-level import here would be circular.
    from airunner_services.api.routes.ws_auth import websocket_auth_failed

    return websocket_auth_failed(websocket)


async def _send_chat_error(
    websocket: WebSocket, *, code: str, content: str | None = None
) -> None:
    """Send one terminal error frame with the established wire shape.

    Payloads keep the exact key order the route has always emitted
    (``type``/``code``/``content``/``done``); the ``invalid_request_id``
    shape carries no ``content`` key, so it stays absent unless given.
    """
    payload: dict = {"type": "error", "code": code}
    if content is not None:
        payload["content"] = content
    payload["done"] = True
    await websocket.send_json(payload)


async def _check_rate_limits(
    websocket: WebSocket, *, principal: str, connection_principal: str
) -> bool:
    """Return True when the message must be rejected as rate-limited.

    Checks the per-connection budget before the credential-keyed global
    budget, sending the established ``rate_limited`` error frame for
    whichever budget is exhausted. Both limiters are read as module
    globals at call time so tests can replace them per-test (#2425).
    """
    if not _connection_rate_limiter.allow(connection_principal):
        await _send_chat_error(
            websocket,
            code="rate_limited",
            content="Rate limit exceeded",
        )
        return True
    if not _rate_limiter.allow(principal):
        await _send_chat_error(
            websocket,
            code="rate_limited",
            content="Rate limit exceeded",
        )
        return True
    return False


@router.websocket("/stream")
async def websocket_chat(websocket: WebSocket) -> None:
    """Stream chat responses from the runtime-backed local LLM."""
    if _websocket_auth_error(websocket):
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    await websocket.accept()
    principal = _resolve_principal(websocket)
    connection_principal = _resolve_connection_principal(websocket)
    from airunner_services.data.tenant import (
        get_tenant_key,
        reset_tenant_key,
        set_tenant_key,
    )

    conn_token = set_tenant_key(get_tenant_key())
    pending_events: list[dict] = []
    try:
        client = resolve_llm_client(require_websocket_runtime_registry(websocket))
        await _pump_stream_messages(
            websocket,
            client,
            principal,
            connection_principal,
            pending_events,
            get_tenant_key=get_tenant_key,
        )
    except WebSocketDisconnect:
        logger.info("WebSocket connection closed")
    except HTTPException as exc:
        await websocket.send_json(
            {"type": "error", "content": exc.detail, "done": True}
        )
    except Exception as exc:
        logger.error("WebSocket error: %s", exc, exc_info=True)
        await websocket.send_json(
            {
                "type": "error",
                # Generic message only; exception detail stays in the log
                # (CodeQL py/stack-trace-exposure, GitHub issue #2079).
                "content": "Server error",
                "done": True,
            }
        )
    finally:
        reset_tenant_key(conn_token)


async def _pump_stream_messages(
    websocket: WebSocket,
    client,
    principal: str,
    connection_principal: str,
    pending_events: list[dict],
    get_tenant_key,
) -> None:
    """Run the receive/rate-limit/dispatch loop for one connection."""
    while True:
        try:
            data = await receive_json_or_pending(websocket, pending_events)
        except ValueError:
            # Malformed JSON (json.JSONDecodeError, a ValueError
            # subclass): reject with the same deterministic
            # invalid_request code as a structurally-wrong-but-valid
            # -JSON payload, and keep the connection open, instead of
            # falling through to the generic exception handler below
            # (which would close the connection on every parse error).
            await _send_chat_error(
                websocket,
                code="invalid_request",
                content="Invalid request",
            )
            continue

        if await _check_rate_limits(
            websocket,
            principal=principal,
            connection_principal=connection_principal,
        ):
            continue

        await _dispatch_stream_message(
            websocket, client, data, pending_events, get_tenant_key
        )


async def _dispatch_stream_message(
    websocket: WebSocket,
    client,
    data,
    pending_events: list[dict],
    get_tenant_key,
) -> None:
    """Route one received message to client-chat or the owned-request path."""
    if is_client_chat(data):
        request_id = resolve_request_id(data.get("request_id"))
        if request_id is None:
            await _send_chat_error(websocket, code="invalid_request_id")
            return
        await stream_client_chat(
            websocket,
            client,
            data,
            request_id=request_id,
            owner=websocket_owner(websocket, get_tenant_key()),
            pending_events=pending_events,
        )
        return

    try:
        parsed = parse_stream_message(data)
    except ValidationError:
        await _send_chat_error(
            websocket,
            code="invalid_request",
            content="Invalid request",
        )
        return
    except LLMStreamValidationError as exc:
        await _send_chat_error(
            websocket, code=exc.code, content="Request rejected"
        )
        return
    request_id = resolve_request_id(parsed.request_id)
    if request_id is None:
        await _send_chat_error(websocket, code="invalid_request_id")
        return
    await stream_owned_request(
        websocket,
        client,
        websocket_envelope(parsed.model_dump(), request_id),
        request_id,
        websocket_owner(websocket, get_tenant_key()),
        websocket_chunk,
        pending_events,
    )
