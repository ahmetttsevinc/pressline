"""The web application factory: ``uvicorn pressline.api.app:create_app --factory``.

``create_app`` assembles routes, middleware and problem handlers; the
lifespan builds the runtime collaborators (``state.AppState``) and tears
them down again:

- the async engine and the application services (``build_services``),
- an ``IngestPipeline`` for CSV upload and REST push,
- an ``httpx.AsyncClient`` for the simulator control API (demo panel),
- a ``PgListener`` on ``LIVE_CHANNEL`` feeding the WebSocket ``LiveHub``.

The HTML UI plugs in through ``include_web``: if ``pressline.web.routes``
exists, its ``register(app)`` is called after the API routes are installed.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import importlib.util
import time
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

import httpx
from fastapi import FastAPI

from pressline.api import docs_page, websocket
from pressline.api.demo import SIMULATOR_TIMEOUT_SECONDS, SimulatorControl
from pressline.api.middleware import install_middleware
from pressline.api.problems import install_problem_handlers
from pressline.api.ratelimit import TokenBucketLimiter
from pressline.api.routers import API_PREFIX, api_router, root_router
from pressline.api.state import STATE_ATTRIBUTE, AppState
from pressline.api.websocket import LiveHub
from pressline.auth.passwords import PasswordHasher
from pressline.config import Settings, get_settings
from pressline.ingest.pipeline import IngestPipeline
from pressline.logging import configure_logging, get_logger
from pressline.persistence.db import asyncpg_dsn, create_engine, create_session_factory
from pressline.persistence.migrations import DEFAULT_ALEMBIC_INI
from pressline.persistence.notify import PgListener
from pressline.persistence.uow import create_uow_factory
from pressline.ports.clock import Clock, SystemClock
from pressline.ports.repositories import LIVE_CHANNEL
from pressline.services import build_services

WEB_ROUTES_MODULE: Final = "pressline.web.routes"
PUMP_STOP_TIMEOUT_SECONDS: Final = 5.0

API_DESCRIPTION: Final = (
    "PressLine REST API. Browsers authenticate with the session cookie set by "
    "POST /api/v1/auth/login and send the returned CSRF token in the X-CSRF-Token "
    "header with every state-changing request; ingest clients use X-API-Key. "
    "Errors are RFC 9457 problem details (application/problem+json)."
)

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class AppOptions:
    """Seams for tests and tools; production uses the defaults."""

    clock: Clock = field(default_factory=SystemClock)
    hasher: PasswordHasher | None = None
    """``None``: production argon2 parameters."""
    simulator_transport: httpx.AsyncBaseTransport | None = None
    """Replaces the network transport to the simulator control API."""
    rate_limit_clock: Callable[[], float] = time.monotonic
    alembic_ini: Path = DEFAULT_ALEMBIC_INI


def create_app(settings: Settings | None = None, options: AppOptions | None = None) -> FastAPI:
    """Build the application.

    Without ``settings`` this is the process entry point: settings come from
    the environment and logging is configured. Tests pass their own settings
    and leave the logging setup of the test runner alone.
    """
    if settings is None:
        settings = get_settings()
        configure_logging(settings.log_level, json_output=settings.log_json)
    settings.validate_for_production()
    options = options or AppOptions()
    limiter = TokenBucketLimiter(settings.web.rate_limits, clock=options.rate_limit_clock)

    app = FastAPI(
        title="PressLine",
        version=settings.version,
        description=API_DESCRIPTION,
        openapi_url=f"{API_PREFIX}/openapi.json",
        docs_url=None,
        redoc_url=None,
        lifespan=_lifespan_factory(settings, options, limiter),
    )
    install_problem_handlers(app)
    install_middleware(app, settings)
    app.include_router(root_router())
    app.include_router(api_router())
    app.include_router(websocket.router)
    app.include_router(docs_page.router)
    include_web(app)
    return app


def include_web(app: FastAPI) -> None:
    """Let the HTML UI register its routes, static files and problem renderer, if installed.

    The UI lives in ``pressline.web.routes`` and exposes ``register(app)``.
    ``find_spec`` only checks that the module exists; an import error inside
    the UI module is a real error and is not swallowed.
    """
    if importlib.util.find_spec(WEB_ROUTES_MODULE) is None:
        return
    module = importlib.import_module(WEB_ROUTES_MODULE)
    module.register(app)


def _lifespan_factory(
    settings: Settings, options: AppOptions, limiter: TokenBucketLimiter
) -> Callable[[FastAPI], contextlib.AbstractAsyncContextManager[None]]:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            engine = create_engine(settings.database, application_name="pressline-web")
            stack.push_async_callback(engine.dispose)
            uow_factory = create_uow_factory(create_session_factory(engine))
            http = await stack.enter_async_context(
                httpx.AsyncClient(
                    base_url=settings.web.simulator_control_url,
                    transport=options.simulator_transport,
                    timeout=SIMULATOR_TIMEOUT_SECONDS,
                )
            )
            hub = LiveHub()
            listener = PgListener(
                asyncpg_dsn(settings.database.url),
                LIVE_CHANNEL,
                application_name="pressline-web-listener",
            )
            await listener.start()
            pump = asyncio.create_task(hub.pump(listener.payloads()), name="live-hub-pump")
            stack.push_async_callback(_wait_for_pump, pump)
            stack.push_async_callback(listener.stop)  # runs first: ends the pump's iteration
            setattr(
                app.state,
                STATE_ATTRIBUTE,
                AppState(
                    settings=settings,
                    clock=options.clock,
                    engine=engine,
                    services=build_services(uow_factory, options.clock, settings, options.hasher),
                    pipeline=IngestPipeline(
                        uow_factory, settings.spc, settings.ingest, options.clock
                    ),
                    simulator=SimulatorControl(http),
                    hub=hub,
                    listener=listener,
                    rate_limiter=limiter,
                    alembic_ini=options.alembic_ini,
                ),
            )
            _log.info("web_started", env=settings.env, demo_mode=settings.demo_mode)
            yield
            _log.info("web_stopping")

    return lifespan


async def _wait_for_pump(pump: asyncio.Task[None]) -> None:
    try:
        async with asyncio.timeout(PUMP_STOP_TIMEOUT_SECONDS):
            await pump
    except TimeoutError:
        pump.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await pump
