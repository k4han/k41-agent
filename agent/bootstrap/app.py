from __future__ import annotations

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager, suppress
from copy import deepcopy
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.middleware.cors import CORSMiddleware

from agent.bootstrap.version import APP_VERSION
from agent.bootstrap.event_loop import get_event_loop_factory
from agent.shared.infrastructure.http_logging import HTTPLoggingMiddleware, LogViewerAccessFilter
from agent.shared.infrastructure.csrf_protection import CSRFProtectionMiddleware, CSRF_HEADER_NAME
from agent.shared.infrastructure.http_errors import register_http_exception_handlers

from agent.bootstrap.container import AppContainer, activate_context_container, restore_context_container

if TYPE_CHECKING:
    from agent.bootstrap.settings import BootstrapConfig

log_level = "INFO"
logging.basicConfig(
    level=getattr(logging, log_level, logging.INFO),
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
)
logger = logging.getLogger(__name__)

SHUTDOWN_SIGNAL = Path.home() / ".k41-agent" / "shutdown.signal"
SERVER_GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS = 2

_default_container: AppContainer | None = None
_default_app: FastAPI | None = None
_default_lock = RLock()


def _get_default_container() -> AppContainer:
    """Share bootstrap configuration without constructing the web application."""
    global _default_container
    with _default_lock:
        if _default_container is None:
            from agent.bootstrap.container import create_app_container

            _default_container = create_app_container()
        return _default_container


def _get_default_app() -> FastAPI:
    """Construct the default ASGI application only when it is requested."""
    global _default_app
    with _default_lock:
        if _default_app is None:
            _default_app = create_app(container=_get_default_container())
        return _default_app


def __getattr__(name: str):
    if name == "app":
        return _get_default_app()
    if name == "settings":
        return _get_default_container().bootstrap_config
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | {"app", "settings"})


class ContainerActivationMiddleware:
    """Re-activate the app container for every incoming request context.

    Lifespan startup activates the container inside the lifespan task only,
    while request handlers run in separate tasks that do not inherit that
    context. Activating per request guarantees handlers resolve this app's
    container instead of a stale process default.
    """

    def __init__(self, app, container) -> None:
        self.app = app
        self.container = container

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        token = activate_context_container(self.container)
        try:
            await self.app(scope, receive, send)
        finally:
            restore_context_container(token)


async def _warm_dashboard_caches() -> None:
    try:
        from agent.modules.tools import get_builtin_tool_config_schemas, seed_tool_runtime_defaults

        await asyncio.to_thread(get_builtin_tool_config_schemas)
        seeded = seed_tool_runtime_defaults()
        if seeded:
            logger.info("Seeded %s tool runtime config default(s).", seeded)
    except Exception as exc:
        logger.warning("Failed to seed tool runtime defaults: %s", exc)

    try:
        from agent.delivery.http.dashboard.routes.helpers.agents import (
            warm_agent_options_caches,
        )

        started = time.perf_counter()
        await warm_agent_options_caches()
        logger.info(
            "Dashboard agent options warmed in %.1fms.",
            (time.perf_counter() - started) * 1000,
        )
    except Exception as exc:
        logger.warning("Failed to warm dashboard agent options: %s", exc)


def create_app(bootstrap_config: BootstrapConfig | None = None, container=None) -> FastAPI:
    from agent.bootstrap.container import create_app_container, set_active_container
    from agent.bootstrap.runtime import AppRuntime
    from agent.delivery.http import (
        api_router,
        custom_webhook_router,
        dashboard_router,
        github_webhook_router,
        google_calendar_router,
        telegram_webhook_router,
        zalo_webhook_router,
    )
    from agent.delivery.http.common import LegacyAPIRedirectMiddleware
    from agent.delivery.http.dashboard.auth_router import router as auth_router
    from agent.delivery.http.dashboard.spa import STATIC_DIR, CachedStaticFiles
    from agent.modules.channels.webhooks import WEBHOOK_PATH_PREFIX

    if container is None:
        # create_app_container loads bootstrap config through its own config
        # service, so this path never spawns a process-default container.
        container = create_app_container(bootstrap_config=bootstrap_config)
    else:
        if bootstrap_config is not None:
            container.bootstrap_config = bootstrap_config
    bootstrap_config = container.bootstrap_config
    # Activate now so every task spawned later inherits this container.
    set_active_container(container)
    runtime = AppRuntime(container=container)

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI):
        await runtime.startup()
        warmup_task = (
            asyncio.create_task(_warm_dashboard_caches(), name="dashboard-cache-warmup")
            if bootstrap_config.enable_dashboard else None
        )
        try:
            yield
        finally:
            if warmup_task is not None:
                warmup_task.cancel()
                await asyncio.gather(warmup_task, return_exceptions=True)
            await runtime.shutdown()

    fastapi_app = FastAPI(
        title="Kaka Agent API",
        description=(
            "AI agent runtime with multi-platform chat, GitHub automation, "
            "MCP server integration, and a full management dashboard."
        ),
        version=APP_VERSION,
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_tags=[
            {"name": "agent", "description": "Chat, streaming, and core agent API endpoints."},
            {"name": "mcp", "description": "MCP server marketplace: search, install, and manage servers."},
            {"name": "github", "description": "GitHub webhook receiver."},
            {"name": "telegram", "description": "Telegram webhook receiver."},
            {"name": "zalo", "description": "Zalo webhook receiver."},
            {"name": "custom-webhooks", "description": "Custom channel notification webhook receiver."},
            {"name": "auth", "description": "Admin login, logout, and password management."},
            {"name": "dashboard", "description": "Dashboard overview, sessions, and channel management."},
        ],
    )

    fastapi_app.state.container = container
    fastapi_app.state.runtime = runtime
    fastapi_app.state.channel_manager = runtime.channel_manager
    fastapi_app.state.bootstrap_config = bootstrap_config
    fastapi_app.state.config_service = container.config_service
    fastapi_app.state.github_automation_service = container.github_service
    fastapi_app.state.started_at = time.time()

    register_http_exception_handlers(fastapi_app)

    # CSRF protection middleware - protects against cross-site request forgery
    if bootstrap_config.csrf_protection_enabled:
        logger.info("CSRF protection is enabled")
        fastapi_app.add_middleware(
            CSRFProtectionMiddleware,
            enabled=True,
            exempt_paths={
                "/health",
                "/docs",
                "/redoc",
                "/openapi.json",
                "/login",  # Login page needs to be accessible without CSRF token
                "/channels/github/webhook",  # Webhooks use signature verification instead
                "/channels/telegram/webhook",
                "/channels/zalo/webhook",
                WEBHOOK_PATH_PREFIX,
            },
        )
    else:
        logger.warning("CSRF protection is disabled - not recommended for production")

    fastapi_app.add_middleware(HTTPLoggingMiddleware)

    # CORS configuration - use whitelist from config instead of allowing all origins
    cors_origins = bootstrap_config.cors_origins
    logger.info("CORS allowed origins: %s", cors_origins)
    fastapi_app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
        expose_headers=[CSRF_HEADER_NAME, "X-Run-ID", "X-Thread-ID", "X-Stream-Version"],
    )

    if bootstrap_config.enable_api:
        fastapi_app.include_router(api_router)
        from agent.delivery.http.api.events_v2 import router as events_v2_router
        fastapi_app.include_router(events_v2_router)
        # Backward compatibility: redirect /api/* to /v1/api/*
        fastapi_app.add_middleware(LegacyAPIRedirectMiddleware)

    fastapi_app.include_router(telegram_webhook_router)
    fastapi_app.include_router(zalo_webhook_router)
    fastapi_app.include_router(github_webhook_router)
    fastapi_app.include_router(custom_webhook_router)
    fastapi_app.include_router(google_calendar_router)

    if bootstrap_config.enable_dashboard:
        fastapi_app.include_router(auth_router)
        from agent.delivery.http.dashboard.routes.browser import viewer_router
        fastapi_app.include_router(viewer_router)
        from agent.delivery.http.dashboard.routes.computers import viewer_router as computer_viewer_router
        fastapi_app.include_router(computer_viewer_router)
        from agent.delivery.http.dashboard.routes.workspace_terminals import viewer_router as terminal_viewer_router
        fastapi_app.include_router(terminal_viewer_router)
        dashboard_assets_app = CachedStaticFiles(directory=STATIC_DIR, check_dir=False)
        fastapi_app.mount(
            "/dashboard-assets",
            dashboard_assets_app,
            name="dashboard-assets",
        )

    @fastapi_app.get("/favicon.ico", include_in_schema=False)
    async def favicon() -> Response:
        candidates = [
            STATIC_DIR / "favicon.ico",
            Path(__file__).parent / "resources" / "tray.ico",
            Path(__file__).parent / "resources" / "favicon.ico",
        ]
        for p in candidates:
            if p.is_file():
                return FileResponse(p, media_type="image/x-icon")
        return Response(status_code=404)

    @fastapi_app.get("/favicon-yellow.ico", include_in_schema=False)
    async def favicon_yellow() -> Response:
        candidates = [
            STATIC_DIR / "favicon-yellow.ico",
            Path(__file__).parent / "resources" / "tray-yellow.ico",
            Path(__file__).parent / "resources" / "favicon-yellow.ico",
        ]
        for p in candidates:
            if p.is_file():
                return FileResponse(p, media_type="image/x-icon")
        return Response(status_code=404)

    @fastapi_app.get("/health")
    async def health(request: Request):
        from agent.modules.channels import list_channel_statuses

        current_settings: BootstrapConfig = request.app.state.bootstrap_config
        channel_manager = request.app.state.channel_manager
        return {
            "status": "ok",
            "version": APP_VERSION,
            "started_at": getattr(request.app.state, "started_at", None),
            "web": current_settings.enable_web,
            "features": {
                "api": current_settings.enable_api,
                "dashboard": current_settings.enable_dashboard,
            },
            "services": list_channel_statuses(channel_manager),
        }

    # Outermost middleware: resolve this app's container inside request tasks.
    @fastapi_app.get("/ready")
    async def ready():
        from agent.bootstrap.readiness import persistence_is_ready

        available = runtime._started and await persistence_is_ready(container)
        return JSONResponse(
            {"status": "ready" if available else "not_ready", "version": APP_VERSION},
            status_code=200 if available else 503,
        )

    if bootstrap_config.enable_dashboard:
        # The dashboard includes the SPA fallback and must follow all endpoints
        # and mounts, including any new namespaces added above.
        fastapi_app.include_router(dashboard_router)

    fastapi_app.add_middleware(ContainerActivationMiddleware, container=container)

    return fastapi_app


async def main() -> None:
    container = _get_default_container()
    settings = container.bootstrap_config
    if settings.enable_web:
        log_config = deepcopy(uvicorn.config.LOGGING_CONFIG)
        log_config["filters"] = {"exclude_log_viewer": {"()": LogViewerAccessFilter}}
        log_config["handlers"]["access"]["filters"] = ["exclude_log_viewer"]
        config = uvicorn.Config(
            app=_get_default_app(),
            host=settings.host,
            port=settings.port,
            reload=False,
            loop="asyncio",
            log_config=log_config,
            timeout_graceful_shutdown=SERVER_GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS,
        )
        server = uvicorn.Server(config)

        async def monitor_shutdown_signal():
            from agent.bootstrap.process_utils import consume_shutdown_signal

            while True:
                if consume_shutdown_signal(SHUTDOWN_SIGNAL, os.getpid()):
                    logger.info("Shutdown signal received. Stopping server...")
                    server.should_exit = True
                    return
                await asyncio.sleep(0.5)

        shutdown_task = asyncio.create_task(monitor_shutdown_signal())
        logger.info("Starting web host on %s:%s", settings.host, settings.port)
        await server.serve()
        shutdown_task.cancel()
        with suppress(asyncio.CancelledError):
            await shutdown_task
        return

    logger.info("Web host disabled. Running managed channels only.")
    from agent.bootstrap.runtime import AppRuntime

    runtime = AppRuntime(container=container)
    await runtime.startup()
    try:
        from agent.bootstrap.process_utils import consume_shutdown_signal

        while True:
            if consume_shutdown_signal(SHUTDOWN_SIGNAL, os.getpid()):
                logger.info("Shutdown signal received. Stopping server...")
                break
            await asyncio.sleep(0.5)
    finally:
        await runtime.shutdown()


def run() -> None:
    try:
        loop_factory = get_event_loop_factory(_get_default_container().database_type)
        asyncio.run(main(), loop_factory=loop_factory)
    except KeyboardInterrupt:
        logger.info("Shutdown requested by user.")


__all__ = ["app", "create_app", "main", "run", "settings"]
