"""Integration test fixtures: one TimescaleDB container for the whole session.

Everything below ``tests/integration`` is marked ``integration`` automatically.
Run with Docker available, e.g. ``uv run pytest tests/integration``.

Fixtures (pick the narrowest one you need):

``uow_factory``
    A ``UnitOfWorkFactory`` on an empty, migrated database. The usual entry
    point for pipeline, service and API tests::

        async def test_x(uow_factory):
            async with uow_factory() as uow:
                ...
                await uow.commit()

``clean_db``
    Empties every table before the test (``truncate_all``) and returns the
    engine. ``uow_factory`` depends on it, so tests using either start empty.

``engine`` / ``session_factory`` (session scope)
    The shared ``AsyncEngine`` on the migrated database and its session factory.
    Using ``engine`` alone does **not** clean the database.

``alembic_ini`` (session scope)
    Path of ``alembic.ini``, for tests that run migrations themselves.

``database_url`` / ``database_settings`` (session scope)
    The container's ``postgresql+asyncpg://`` URL and matching
    ``DatabaseSettings`` (compression and retention disabled). While the session
    runs, ``PRESSLINE_DATABASE__URL`` points at the container, so
    ``get_settings()`` (and anything built from it, e.g. ``create_app()``)
    uses the test database.

All async fixtures and tests share the session-scoped event loop configured in
``pyproject.toml``; the engine must never be used from another loop.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from testcontainers.community.postgres import PostgresContainer

from pressline.config import DatabaseSettings, get_settings
from pressline.persistence import TIMESCALEDB_IMAGE
from pressline.persistence.db import create_engine, create_session_factory
from pressline.persistence.maintenance import truncate_all
from pressline.persistence.migrations import run_migrations
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory

INTEGRATION_DIR = Path(__file__).parent
ALEMBIC_INI = INTEGRATION_DIR.parents[1] / "alembic.ini"


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Mark every test below ``tests/integration`` with ``integration``."""
    for item in items:
        if item.path.is_relative_to(INTEGRATION_DIR):
            item.add_marker(pytest.mark.integration)


@pytest.fixture(scope="session")
def alembic_ini() -> Path:
    """Path of the repository's ``alembic.ini`` (independent of the working directory)."""
    return ALEMBIC_INI


@pytest.fixture(scope="session")
def timescale_container() -> Iterator[PostgresContainer]:
    """A throw-away TimescaleDB server, started once per test session."""
    container = PostgresContainer(
        TIMESCALEDB_IMAGE,
        username="pressline",
        password="pressline",
        dbname="pressline",
        driver="asyncpg",
    )
    with container:
        yield container


@pytest.fixture(scope="session")
def database_url(timescale_container: PostgresContainer) -> Iterator[str]:
    """The container URL, exported as ``PRESSLINE_DATABASE__URL`` for the session."""
    url: str = timescale_container.get_connection_url()
    patch = pytest.MonkeyPatch()
    patch.setenv("PRESSLINE_DATABASE__URL", url)
    # Tests run without TimescaleDB policies: retention would silently drop
    # rows with fixed historic timestamps.
    patch.setenv(
        "PRESSLINE_DATABASE",
        json.dumps({"measurements_retention_days": None, "measurements_compress_after_days": None}),
    )
    get_settings.cache_clear()
    yield url
    patch.undo()
    get_settings.cache_clear()


@pytest.fixture(scope="session")
def database_settings(database_url: str) -> DatabaseSettings:
    """``DatabaseSettings`` for the container, without compression or retention."""
    return DatabaseSettings(
        url=database_url, measurements_retention_days=None, measurements_compress_after_days=None
    )


@pytest.fixture(scope="session")
async def engine(
    database_settings: DatabaseSettings, alembic_ini: Path
) -> AsyncIterator[AsyncEngine]:
    """The shared engine. Runs ``alembic upgrade head`` once before first use."""
    engine = create_engine(database_settings, application_name="pressline-tests")
    async with engine.begin() as connection:
        await run_migrations(connection, ini_path=alembic_ini)
    yield engine
    await engine.dispose()


@pytest.fixture(scope="session")
def session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Session factory bound to the shared engine."""
    return create_session_factory(engine)


@pytest.fixture
async def clean_db(engine: AsyncEngine) -> AsyncEngine:
    """Empty every table before the test and return the engine."""
    async with engine.begin() as connection:
        await truncate_all(connection)
    return engine


@pytest.fixture
def uow_factory(
    clean_db: AsyncEngine, session_factory: async_sessionmaker[AsyncSession]
) -> SqlAlchemyUnitOfWorkFactory:
    """A unit of work factory on an empty database."""
    return SqlAlchemyUnitOfWorkFactory(session_factory)
