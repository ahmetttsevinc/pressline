"""Fixtures for HTTP-level tests of the web application (JSON API now, HTML UI later).

Every test gets a fresh application (``create_app``) whose lifespan really
runs: its own engine on the shared, emptied test database, the services, the
pipeline, the ``LISTEN`` connection. Requests go through
``httpx.ASGITransport``, i.e. through the complete middleware stack.

Fixtures
    ``world``          seeded people (``admin``, ``operator``, ``qa``, ``qa2``; passwords
                       in ``PASSWORDS``), machine ``PRESS01`` (36 stations), product PARA-500
    ``api_settings``   the ``Settings`` the app is built with (demo mode on, small SPC
                       baseline); override fields with ``make_app(**changes)``
    ``fake_simulator`` scripted stand-in for the simulator control API (records requests)
    ``rate_clock``     the rate limiter's monotonic clock; ``rate_clock.advance(seconds)``
    ``clock``          the application's ``FixedClock`` (audit, alarms, batch timestamps)
    ``app``            the application (lifespan not yet started)
    ``client``         an ``httpx.AsyncClient`` on ``app`` with the lifespan running
    ``app_state``      the running application's ``AppState``

Helpers
    ``await login(client, "qa")`` logs in (the cookie stays in the client) and
    returns the CSRF token; pass ``headers=csrf(token)`` with every write.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from tests.integration.api.api_helpers import (
    BASE_URL,
    BASELINE,
    SIMULATOR_URL,
    AppFactory,
    FakeSimulator,
    ManualMonotonic,
    World,
    serving,
)
from tests.integration.services.service_helpers import PARA_500, PASSWORDS, STATIONS, T0, People

from pressline.api.app import AppOptions, create_app
from pressline.api.state import STATE_ATTRIBUTE, AppState
from pressline.auth.passwords import FAST_INSECURE_PARAMETERS, PasswordHasher
from pressline.config import DatabaseSettings, Settings, SpcSettings, WebSettings
from pressline.domain.models import Role
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory
from pressline.ports.clock import FixedClock


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(T0)


@pytest.fixture
def hasher() -> PasswordHasher:
    return PasswordHasher(FAST_INSECURE_PARAMETERS)


@pytest.fixture
def rate_clock() -> ManualMonotonic:
    return ManualMonotonic()


@pytest.fixture
def fake_simulator() -> FakeSimulator:
    return FakeSimulator()


@pytest.fixture
def api_settings(database_settings: DatabaseSettings) -> Settings:
    return Settings(
        env="test",
        demo_mode=True,
        public_url=BASE_URL,
        version="1.2.3",
        git_sha="abc1234",
        built_at="2026-12-01T00:00:00Z",
        database=database_settings,
        spc=SpcSettings(baseline_subgroups=BASELINE, chart_points=10),
        web=WebSettings(simulator_control_url=SIMULATOR_URL, websocket_heartbeat_seconds=0.2),
    )


@pytest.fixture
def app_options(
    clock: FixedClock,
    hasher: PasswordHasher,
    fake_simulator: FakeSimulator,
    rate_clock: ManualMonotonic,
    alembic_ini: Path,
) -> AppOptions:
    return AppOptions(
        clock=clock,
        hasher=hasher,
        simulator_transport=httpx.MockTransport(fake_simulator.handle),
        rate_limit_clock=rate_clock,
        alembic_ini=alembic_ini,
    )


@pytest.fixture
def make_app(api_settings: Settings, app_options: AppOptions) -> AppFactory:
    """Build an app; keyword arguments replace top-level ``Settings`` fields."""

    def build(**changes: Any) -> FastAPI:
        return create_app(api_settings.model_copy(update=changes), app_options)

    return build


@pytest.fixture
async def world(uow_factory: SqlAlchemyUnitOfWorkFactory, hasher: PasswordHasher) -> World:
    roles = {"admin": Role.ADMIN, "operator": Role.OPERATOR, "qa": Role.QA, "qa2": Role.QA}
    async with uow_factory() as uow:
        users = {
            username: await uow.users.add(
                username=username,
                full_name=f"{username.title()} Person",
                password_hash=hasher.hash(PASSWORDS[username]),
                role=role,
            )
            for username, role in roles.items()
        }
        machine = await uow.machines.add(code="PRESS01", name="Press 1", station_count=STATIONS)
        product = await uow.products.add(PARA_500)
        await uow.commit()
    return World(people=People(**users), machine=machine, product=product)


@pytest.fixture
def app(make_app: AppFactory, world: World) -> FastAPI:
    return make_app()


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with serving(app) as running:
        yield running


@pytest.fixture
def app_state(app: FastAPI, client: httpx.AsyncClient) -> AppState:
    """The running application's state (``client`` starts the lifespan)."""
    state = getattr(app.state, STATE_ATTRIBUTE)
    assert isinstance(state, AppState)
    return state
