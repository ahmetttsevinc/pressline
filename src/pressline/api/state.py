"""The typed container of everything the web application builds at startup.

``create_app``'s lifespan creates one ``AppState`` and stores it as
``app.state.pressline``; request handlers and dependencies reach it through
``get_state(request)`` instead of touching untyped ``app.state`` attributes.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

from starlette.requests import HTTPConnection

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine

    from pressline.api.demo import SimulatorControl
    from pressline.api.ratelimit import TokenBucketLimiter
    from pressline.api.websocket import LiveHub
    from pressline.config import Settings
    from pressline.ingest.pipeline import IngestPipeline
    from pressline.persistence.notify import PgListener
    from pressline.ports.clock import Clock
    from pressline.services import Services

STATE_ATTRIBUTE: Final = "pressline"


@dataclass(frozen=True, slots=True)
class AppState:
    """Process-wide collaborators of the web application (one per app instance)."""

    settings: Settings
    clock: Clock
    engine: AsyncEngine
    services: Services
    pipeline: IngestPipeline
    """Shared by CSV upload and REST push; keeps the SPC baseline cache."""
    simulator: SimulatorControl
    hub: LiveHub
    listener: PgListener
    """``LISTEN`` connection feeding ``hub``; ``is_connected`` tells whether live data flows."""
    rate_limiter: TokenBucketLimiter
    alembic_ini: Path


def get_state(connection: HTTPConnection) -> AppState:
    """Return the ``AppState`` of the running application (HTTP request or WebSocket)."""
    state = getattr(connection.app.state, STATE_ATTRIBUTE, None)
    if not isinstance(state, AppState):
        raise RuntimeError("the application lifespan has not run; use create_app()")
    return state
