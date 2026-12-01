"""Async engine and session factory construction."""

from __future__ import annotations

from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from pressline.config import DatabaseSettings


def create_engine(
    settings: DatabaseSettings, *, application_name: str = "pressline"
) -> AsyncEngine:
    """Create the async engine for ``settings.url`` (``postgresql+asyncpg://...``).

    Every connection runs with ``TimeZone = UTC`` so that SQL-side date
    arithmetic matches the UTC-only storage rule. ``application_name`` shows
    up in ``pg_stat_activity``, which makes the service of a session obvious.
    """
    return create_async_engine(
        settings.url,
        pool_size=settings.pool_size,
        pool_pre_ping=True,
        connect_args={
            "server_settings": {"timezone": "UTC", "application_name": application_name},
        },
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Return a session factory whose objects stay readable after commit."""
    return async_sessionmaker(engine, expire_on_commit=False, autoflush=False)


def asyncpg_dsn(url: str) -> str:
    """Turn a SQLAlchemy URL (``postgresql+asyncpg://``) into a plain asyncpg DSN."""
    return make_url(url).set(drivername="postgresql").render_as_string(hide_password=False)
