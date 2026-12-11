"""
FastAPI server implementation for AI Runner.

Provides REST and WebSocket endpoints for remote access to AI Runner's
capabilities including LLM, art generation, TTS, and STT.
"""
from typing import List, Optional, Any, Tuple
from contextlib import asynccontextmanager
import asyncio
import os
import secrets
import threading
import time
import uuid
from ipaddress import ip_address
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from starlette.middleware.base import RequestResponseEndpoint
from starlette.requests import HTTPConnection
import uvicorn

from airunner_common.settings import AIRUNNER_LOG_LEVEL
from airunner_services.utils.application import get_logger
from airunner_services.api.routes import (
    art,
    catalog_bootstrap,
    conversations,
    daemon,
    domain_resources,
    downloads,
    events,
    health,
    llm,
    persistence,
    pii_stream_routes,
    setup,
    stt,
    tts,
    tts_ws,
    video,
    world_tick_routes,
)
from airunner_services.api.routes.client_bundle import mount_client_bundle
from airunner_services.api.routes import legacy as legacy_routes
from airunner_services.api.loopback_token import get_or_create_loopback_token
from airunner_services.data.tenant import reset_tenant_key, set_tenant_key
from airunner_services.runtimes.bootstrap import build_runtime_registry
from airunner_services.api.admission_middleware import AdmissionMiddleware


logger = get_logger(__name__, AIRUNNER_LOG_LEVEL)


async def _close_runtime_registry_clients(runtime_registry: Any) -> None:
    """Close each registered runtime client once during API shutdown."""
    if runtime_registry is None:
        return
    closed: set[int] = set()
    for route in runtime_registry.list_routes():
        try:
            client = runtime_registry.resolve(
                route.runtime,
                route.provider,
                route.deployment_mode,
            )
        except (KeyError, AttributeError):
            continue
        close = getattr(client, "close", None)
        identity = id(client)
        if not callable(close) or identity in closed:
            continue
        closed.add(identity)
        try:
            await asyncio.to_thread(close)
        except Exception:
            logger.exception("Failed to close runtime client during shutdown")


def access_logs_enabled() -> bool:
    """Return whether uvicorn access logs should be emitted."""
    return os.environ.get("AIRUNNER_API_ACCESS_LOG", "0") == "1"


def _resolve_runtime_registry(app_instance: Any) -> Optional[Any]:
    """Return or create the runtime registry for an app instance."""
    runtime_registry = getattr(app_instance, "runtime_registry", None)
    if runtime_registry is not None:
        return runtime_registry

    try:
        runtime_registry = build_runtime_registry(app_instance=app_instance)
    except Exception:
        logger.exception("Failed to build runtime registry")
        return None

    try:
        setattr(app_instance, "runtime_registry", runtime_registry)
    except Exception:
        logger.debug("Unable to attach runtime registry to app instance")
    return runtime_registry


def _resolve_lifecycle_service(app_instance: Any) -> Optional[Any]:
    """Return the lifecycle service attached to an app instance."""
    return getattr(app_instance, "lifecycle_service", None)


def is_loopback_host(host: str) -> bool:
    """Return whether one host value denotes a loopback address."""
    if not host:
        return False

    normalized = host.strip().lower()
    if normalized in {"localhost", "127.0.0.1", "::1"}:
        return True

    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def is_loopback_request(conn: HTTPConnection) -> bool:
    """Return whether one connection arrived over loopback.

    ``client.host`` is the direct TCP peer as seen by this server: there
    is intentionally no ``X-Forwarded-For`` handling here. Do not put a
    reverse proxy in front of this port unless the proxy itself enforces
    the auth policy, because a proxied deployment would see the proxy's
    address (not the real client's) and fail closed to 401 for every
    loopback-authenticated caller.
    """
    client = getattr(conn, "client", None)
    if not client:
        return False
    return is_loopback_host(getattr(client, "host", ""))


def _provided_bearer_or_api_key(conn: HTTPConnection, header_name: str) -> str:
    """Return one auth credential from a header or Authorization bearer."""
    provided = (conn.headers.get(header_name) or "").strip()
    if not provided:
        auth = (conn.headers.get("authorization") or "").strip()
        if auth.lower().startswith("bearer "):
            provided = auth.split(" ", 1)[-1].strip()
    return provided


def _is_api_claimed_path(request: Request) -> bool:
    """Return True when an API route fully claims the request path.

    Anything no API route claims (static mounts, docs) may be fetched
    by a header-less first navigation much like a browser WebSocket
    handshake — so the query-string token stays accepted there, and
    only there, for plain HTTP (issue #2424). Mounts are skipped here
    because a mount only partially matches by prefix.
    """
    from starlette.routing import Match, Mount

    scope = request.scope
    for route in request.app.routes:
        if isinstance(route, Mount):
            continue
        match, _ = route.matches(scope)
        if match == Match.FULL:
            return True
    return False


def authenticate_connection(
    conn: HTTPConnection,
    *,
    api_key: str,
    require_api_key: bool,
    insecure_no_auth: bool,
    allow_query_token: bool = False,
) -> Tuple[bool, int]:
    """Apply the API-key/loopback-token policy to an HTTP or WebSocket conn.

    Shared by the HTTP auth middleware and the LLM WebSocket route so both
    surfaces enforce the identical policy instead of two hand-kept copies.
    Returns ``(allowed, status_code)``; ``status_code`` is only meaningful
    when ``allowed`` is False.
    """
    if require_api_key:
        provided = _provided_bearer_or_api_key(conn, "x-api-key")
        if not provided or not secrets.compare_digest(provided, api_key):
            return False, 401
        return True, 200

    if insecure_no_auth:
        return True, 200

    if not is_loopback_request(conn):
        return False, 401

    expected_token = get_or_create_loopback_token()
    provided_token = _provided_bearer_or_api_key(conn, "x-airunner-token")
    if not provided_token:
        # Browsers cannot set headers on a WebSocket upgrade, so a
        # browser client sends the loopback token in the query string
        # instead. Plain HTTP must always use the header — a query
        # token would land in access logs, proxies, and shell history
        # — except the static bundle surface, which cannot carry
        # headers either (issue #2424).
        scope = getattr(conn, "scope", None)
        scope_type = scope.get("type") if isinstance(scope, dict) else None
        if scope_type == "websocket" or allow_query_token:
            provided_token = (conn.query_params.get("token") or "").strip()
    if not provided_token or not secrets.compare_digest(
        provided_token, expected_token
    ):
        return False, 401

    return True, 200


def is_allowed_origin(origin: str, allowed_origins: List[str]) -> bool:
    """Match a WebSocket ``Origin`` header against an explicit allowlist.

    Only exact ``scheme://host`` matches (optionally with a literal
    ``:*`` suffix meaning "any port on this host") are accepted. This
    deliberately avoids prefix/substring matching, which would also let
    through unrelated hosts such as ``http://localhost.evil.example``.
    """
    if not origin:
        return False
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return False
    if not parsed.scheme or not parsed.hostname:
        return False
    origin_host = f"{parsed.scheme}://{parsed.hostname}"

    for pattern in allowed_origins or []:
        if pattern == "*":
            return True
        if pattern.endswith(":*"):
            if origin_host == pattern[: -len(":*")]:
                return True
            continue
        if pattern == origin:
            return True
    return False


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Lifespan context manager for startup/shutdown tasks.

    Args:
        app: FastAPI application instance
    """
    # Startup
    logger.info("FastAPI server starting...")
    yield
    # Shutdown
    logger.info("FastAPI server shutting down...")
    from airunner_services.utils.job_tracker import JobTracker

    await JobTracker().shutdown_art_jobs()
    await _close_runtime_registry_clients(
        getattr(app.state, "runtime_registry", None)
    )


_DEFAULT_CORS_ORIGINS: Tuple[str, ...] = (
    "http://localhost",
    "http://localhost:*",
    "http://127.0.0.1",
    "http://127.0.0.1:*",
    "https://uwuchat.com",
    "https://www.uwuchat.com",
    "https://airunner.art",
    "https://www.airunner.art",
)
_LOOPBACK_ORIGIN_REGEX = r"^http://(localhost|127\.0\.0\.1)(:\d+)?$"


def _resolve_allowed_origins(
    allowed_origins: Optional[list],
) -> list[str]:
    """Merge default/explicit CORS origins with ``AIRUNNER_CORS_ORIGINS``."""
    base = (
        list(_DEFAULT_CORS_ORIGINS)
        if allowed_origins is None
        else list(allowed_origins)
    )
    extra = (os.environ.get("AIRUNNER_CORS_ORIGINS") or "").strip()
    if extra:
        for item in extra.split(","):
            origin = item.strip().rstrip("/")
            if origin and origin not in base:
                base.append(origin)
    if "*" in base:
        raise ValueError(
            "Refusing wildcard CORS origin with credentials enabled: "
            "a '*' origin together with allow_credentials=True would "
            "expose authenticated responses to any site."
        )
    return base


def _configure_cors(
    app: FastAPI,
    allowed_origins: Optional[list],
    enable_cors: bool,
    *,
    api_key: str,
    require_api_key: bool,
    insecure_no_auth: bool,
    allowed_tenants: set[str],
) -> list:
    """Configure CORS and stash the shared auth/tenant snapshot on state."""
    resolved_origins = _resolve_allowed_origins(allowed_origins)

    # Stashed on app.state so the LLM WebSocket route (a separate ASGI
    # scope that FastAPI/Starlette HTTP middleware never runs for) can
    # apply the identical auth/origin policy before accepting a socket.
    app.state.api_key = api_key
    app.state.require_api_key = require_api_key
    app.state.insecure_no_auth = insecure_no_auth
    app.state.allowed_origins = resolved_origins
    # Snapshot of the tenant allowlist shared with the WebSocket tenant
    # scoping in ws_auth, so HTTP and sockets cannot drift apart when
    # the environment changes after startup.
    app.state.allowed_tenants = allowed_tenants

    if enable_cors:
        has_loopback_wild = any(
            o in ("http://localhost:*", "http://127.0.0.1:*")
            for o in resolved_origins
        )
        app.add_middleware(
            CORSMiddleware,
            allow_origins=resolved_origins,
            allow_origin_regex=(
                _LOOPBACK_ORIGIN_REGEX if has_loopback_wild else None
            ),
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
            allow_private_network=True,
        )
        logger.info(f"CORS enabled with origins: {resolved_origins}")
    return resolved_origins


def _register_routers(app: FastAPI) -> None:
    """Include every API router on the app in registration order."""
    for router, prefix, tags in _ROUTER_REGISTRATIONS:
        app.include_router(router, prefix=prefix, tags=tags)

    # Legacy compatibility endpoints for existing clients.
    app.include_router(legacy_routes.router, tags=["legacy"])


_ROUTER_REGISTRATIONS = (
    (health.router, "/api/v1", ["health"]),
    (daemon.router, "/api/v1/daemon", ["daemon"]),
    (llm.router, "/api/v1/llm", ["llm"]),
    (conversations.router, "/api/v1/llm", ["llm", "conversations"]),
    (persistence.router, "/api/v1/state", ["state"]),
    (persistence.router, "/api/v1/persistence", ["persistence"]),
    (domain_resources.settings_router, "/api/v1/settings", ["settings"]),
    # Bootstrap owns GET /bootstrap; the domain catalog router
    # owns /resources/* under the same prefix. No path overlap.
    (catalog_bootstrap.router, "/api/v1/catalog", ["catalog"]),
    (domain_resources.catalog_router, "/api/v1/catalog", ["catalog"]),
    (domain_resources.library_router, "/api/v1/library", ["library"]),
    (domain_resources.workspace_router, "/api/v1/workspace", ["workspace"]),
    (art.router, "/api/v1/art", ["art"]),
    (video.router, "/api/v1/video", ["video"]),
    (world_tick_routes.router, "/api/v1/world", ["world"]),
    (pii_stream_routes.router, "/api/v1/stream", ["stream"]),
    (downloads.router, "/api/v1/downloads", ["downloads"]),
    (setup.router, "/api/v1", ["setup"]),
    (tts.router, "/api/v1/tts", ["tts"]),
    (tts_ws.router, "/api/v1/tts", ["tts"]),
    (stt.router, "/api/v1/stt", ["stt"]),
    (events.router, "/api/v1", ["events"]),
)


def _tenant_middleware_factory(
    *,
    require_api_key: bool,
    allowed_tenants: set[str],
):
    """Return the tenant-scoping HTTP middleware for one app instance."""

    async def tenant_middleware(request: Request, call_next: RequestResponseEndpoint) -> Response:
        """Scope DB operations to the request's tenant/namespace.

        Airunner supports Postgres schema tenancy. We select the schema via a
        per-request ContextVar set here.

        Accepted headers (first one wins):
        - X-Tenant-Key
        - X-Namespace
        """

        header_value = (
            (request.headers.get("x-tenant-key") or "").strip()
            or (request.headers.get("x-namespace") or "").strip()
        )

        # Only allow tenant selection from headers:
        # - Without API key auth: loopback requests only.
        # - With API key auth: allowlist-only.
        tenant_key: Optional[str] = None
        if header_value:
            if require_api_key:
                if allowed_tenants and header_value in allowed_tenants:
                    tenant_key = header_value
            else:
                if is_loopback_request(request):
                    tenant_key = header_value

        token = set_tenant_key(tenant_key)
        try:
            return await call_next(request)
        finally:
            reset_tenant_key(token)

    return tenant_middleware


def _api_key_auth_middleware_factory(
    *,
    api_key: str,
    require_api_key: bool,
    insecure_no_auth: bool,
):
    """Return the API-key/loopback HTTP middleware for one app instance."""

    async def api_key_auth_middleware(request: Request, call_next: RequestResponseEndpoint) -> Response:
        """Enforce API-key or loopback auth for one HTTP request."""
        path = request.url.path

        # Always allow health checks without auth.
        if path in {"/health", "/api/v1/health"}:
            return await call_next(request)

        # When API key auth is disabled, non-loopback requests to /admin/
        # get a distinct 403 (vs. the generic 401 below); everything else
        # follows the shared policy.
        if not require_api_key and not insecure_no_auth:
            if not is_loopback_request(request) and path.startswith(
                "/admin/"
            ):
                return JSONResponse(
                    status_code=403, content={"error": "Forbidden"}
                )

        allowed, status_code = authenticate_connection(
            request,
            api_key=api_key,
            require_api_key=require_api_key,
            insecure_no_auth=insecure_no_auth,
            allow_query_token=not _is_api_claimed_path(request),
        )
        if not allowed:
            return JSONResponse(
                status_code=status_code, content={"error": "Unauthorized"}
            )
        return await call_next(request)

    return api_key_auth_middleware


async def docs_visibility_middleware(request: Request, call_next: RequestResponseEndpoint) -> Response:
    """Hide API docs outside debug mode and loopback clients.

    ``/docs``, ``/redoc``, and ``/openapi.json`` expand the attack
    surface in production, so they answer 404 unless debug mode is
    on or the caller arrived over loopback.
    """
    if request.url.path in {"/docs", "/redoc", "/openapi.json"}:
        debug = os.environ.get("AIRUNNER_DEBUG", "0") == "1"
        if not debug and not is_loopback_request(request):
            return JSONResponse(status_code=404, content={"detail": "Not Found"})
    return await call_next(request)


def create_app(
    allowed_origins: Optional[list] = None,
    enable_cors: bool = True,
    app_instance: Optional[Any] = None,
) -> FastAPI:
    """
    Create and configure FastAPI application.

    Args:
        allowed_origins: List of allowed CORS origins
        enable_cors: Whether to enable CORS
        app_instance: Optional AI Runner app instance for dependency injection

    Returns:
        Configured FastAPI application
    """
    # Store app_instance in app state if provided
    app = _build_app_instance(app_instance)
    _attach_app_instance(app, app_instance)
    api_key, require_api_key, insecure_no_auth, allowed_tenants = (
        _resolve_auth_config()
    )
    _configure_app_middleware(
        app,
        allowed_origins,
        enable_cors,
        api_key=api_key,
        require_api_key=require_api_key,
        insecure_no_auth=insecure_no_auth,
        allowed_tenants=allowed_tenants,
    )
    _register_routers(app)
    _register_root_and_handlers(app)
    return app


def _build_app_instance(app_instance) -> FastAPI:
    """Construct the FastAPI application and its runtime registry state."""
    app = FastAPI(
        title="AI Runner API",
        description="REST and WebSocket API for AI Runner",
        version="1.0.0",
        docs_url="/docs",
        redoc_url="/redoc",
        lifespan=lifespan,
    )

    app.state.runtime_registry = None
    app.state.lifecycle_service = None
    from airunner_services.api.routes.llm_request_registry import (
        ActiveLLMRequestRegistry,
    )
    app.state.active_llm_requests = ActiveLLMRequestRegistry()

    try:
        app.state.runtime_registry = build_runtime_registry(
            app_instance=app_instance,
        )
    except Exception:
        logger.exception("Failed to build runtime registry")
    return app


def _attach_app_instance(app: FastAPI, app_instance) -> None:
    """Bind one app instance and its runtime/lifecycle services to state."""
    if app_instance:
        app.state.airunner_app = app_instance
        if app.state.runtime_registry is not None:
            try:
                setattr(
                    app_instance,
                    "runtime_registry",
                    app.state.runtime_registry,
                )
            except Exception:
                logger.debug("Unable to attach runtime registry to app instance")
        else:
            app.state.runtime_registry = _resolve_runtime_registry(app_instance)
        app.state.lifecycle_service = _resolve_lifecycle_service(app_instance)


def _resolve_auth_config():
    """Resolve API-key/insecure-auth/tenant policy from the environment."""
    # Optional API key auth for production.
    # If AIRUNNER_API_KEY is set, requests must provide it via:
    # - X-API-Key: <key>
    # - Authorization: Bearer <key>
    api_key = (os.environ.get("AIRUNNER_API_KEY") or "").strip()
    require_api_key = bool(api_key)
    insecure_no_auth = os.environ.get("AIRUNNER_INSECURE_NO_AUTH", "0") == "1"
    if insecure_no_auth:
        logger.warning(
            "AIRUNNER_INSECURE_NO_AUTH is enabled: API authentication is "
            "DISABLED. Do not expose this server to untrusted networks."
        )

    allowed_env = (os.environ.get("AIRUNNER_ALLOWED_TENANT_KEYS") or "").strip()
    allowed_tenants = {t.strip() for t in allowed_env.split(",") if t.strip()}
    return api_key, require_api_key, insecure_no_auth, allowed_tenants


def _configure_app_middleware(
    app: FastAPI,
    allowed_origins,
    enable_cors: bool,
    api_key: str,
    require_api_key: bool,
    insecure_no_auth: bool,
    allowed_tenants,
) -> None:
    """Register admission, tenant/auth middleware, and CORS policy."""
    # Registered before auth so rejected credentials never consume capacity.
    app.add_middleware(AdmissionMiddleware)
    app.middleware("http")(
        _tenant_middleware_factory(
            require_api_key=require_api_key,
            allowed_tenants=allowed_tenants,
        )
    )
    app.middleware("http")(
        _api_key_auth_middleware_factory(
            api_key=api_key,
            require_api_key=require_api_key,
            insecure_no_auth=insecure_no_auth,
        )
    )

    _configure_cors(
        app,
        allowed_origins,
        enable_cors,
        api_key=api_key,
        require_api_key=require_api_key,
        insecure_no_auth=insecure_no_auth,
        allowed_tenants=allowed_tenants,
    )


def _register_root_and_handlers(app: FastAPI) -> None:
    """Register the root route, client bundle, and global error handler."""

    @app.get("/")
    async def root() -> dict[str, str]:
        """Root endpoint."""
        return {"status": "ready", "service": "airunner"}

    # Optional: host the built desktop chat client (#2230). Mounted last so
    # it only ever handles paths no API route claimed.
    if mount_client_bundle(app):
        logger.info("Serving the desktop chat client bundle from the daemon")

    app.middleware("http")(docs_visibility_middleware)

    # Global exception handler
    @app.exception_handler(Exception)
    async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        """Return a 500 with a correlation id for one unhandled exception."""
        correlation_id = uuid.uuid4().hex[:12]
        logger.error(
            "Unhandled exception %s: %s",
            correlation_id,
            exc,
            exc_info=True,
        )
        return JSONResponse(
            status_code=500,
            content={
                "error": "Internal server error",
                "correlation_id": correlation_id,
            },
        )


class APIServer:
    """FastAPI server wrapper for AI Runner."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 8188,
        app_instance=None,
        allowed_origins: Optional[list] = None,
        enable_cors: bool = True,
    ):
        """
        Initialize API server.

        Args:
            host: Host to bind to
            port: Port to listen on
            app_instance: Optional App instance for accessing AI Runner internals
            allowed_origins: List of allowed CORS origins
            enable_cors: Whether to enable CORS
        """
        self.host = host
        self.port = port
        self.app_instance = app_instance
        self.app = create_app(allowed_origins, enable_cors, app_instance=app_instance)

        self.server = None
        self.server_thread: Optional[threading.Thread] = None
        self._started_event = threading.Event()

    def start(self):
        """Start the API server (blocking call)."""
        config = uvicorn.Config(
            self.app,
            host=self.host,
            port=self.port,
            log_level="info",
            access_log=access_logs_enabled(),
        )

        self.server = uvicorn.Server(config)
        logger.info(f"Starting API server on {self.host}:{self.port}")
        try:
            self.server.run()
        finally:
            self._started_event.clear()

    def wait_until_started(self, timeout: float = 15.0) -> bool:
        """Return True once uvicorn reports a successful bind.

        Polls the serving thread's ``server.started`` flag, which
        uvicorn sets only after the socket binds. Returns False when
        the timeout elapses or the server thread dies unbound, so a
        dead API never idles silently in the daemon loop (#2423).
        """
        deadline = time.monotonic() + max(0.0, timeout)
        while time.monotonic() < deadline:
            server = self.server
            if server is not None and getattr(
                server, "started", False
            ):
                self._started_event.set()
                return True
            thread = self.server_thread
            if (
                thread is not None
                and thread.ident is not None
                and not thread.is_alive()
            ):
                return False
            time.sleep(0.05)
        return False

    def stop(self, timeout: float = 10.0) -> None:
        """Stop the API server and join the serving thread.

        A server that never finished binding is a silent no-op.
        Otherwise ``should_exit`` is set and the serving thread is
        joined with a bounded wait, warning when it lingers (#2419).
        """
        server = self.server
        if server is None:
            return
        if not self._started_event.is_set() and not getattr(
            server, "started", False
        ):
            logger.warning(
                "API server never finished binding; skipping stop"
            )
            self.server = None
            self.server_thread = None
            return
        logger.info("Stopping API server...")
        server.should_exit = True
        thread = self.server_thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)
            if thread.is_alive():
                logger.warning(
                    "API server thread did not stop "
                    f"within {timeout}s; continuing shutdown"
                )
        self.server = None
        self.server_thread = None
        self._started_event.clear()
