"""Fixtures of the HTML UI tests: the API test fixtures, reused unchanged.

Every test gets a fresh application with a running lifespan on the emptied
test database (see ``tests/integration/api/conftest.py``); requests go
through the complete middleware stack, including sessions and CSRF.
``client`` behaves like a browser: it sends ``Accept: text/html``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from tests.integration.api.conftest import (  # noqa: F401 - fixtures are found by name
    api_settings,
    app,
    app_options,
    app_state,
    clock,
    fake_simulator,
    hasher,
    make_app,
    rate_clock,
    world,
)
from tests.integration.web.web_helpers import browsing


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:  # noqa: F811
    async with browsing(app) as running:
        yield running
