"""Helpers of the HTML UI tests: logging in through the form, reading tokens and test ids."""

from __future__ import annotations

import html
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Final

import httpx
from fastapi import FastAPI
from tests.integration.api.api_helpers import World, serving
from tests.integration.services.service_helpers import PASSWORDS

from pressline.domain.models import Batch
from pressline.services import Services

HTMX: Final = {"HX-Request": "true"}
BROWSER_ACCEPT: Final = "text/html,application/xhtml+xml,*/*;q=0.8"
_CSRF_FIELD: Final = re.compile(r'name="csrf_token" value="([^"]+)"')


def csrf_from(page: str) -> str:
    """The CSRF token embedded in a rendered page's forms."""
    match = _CSRF_FIELD.search(page)
    assert match, "the page has no form with a CSRF token"
    return match.group(1)


async def web_login(client: httpx.AsyncClient, username: str, password: str | None = None) -> str:
    """Log in through the login form and return the session's CSRF token."""
    response = await client.post(
        "/login",
        data={"username": username, "password": password or PASSWORDS[username], "next": "/"},
    )
    assert response.status_code == 303, response.text
    return csrf_from((await client.get("/batches")).text)


def has_testid(page: str, name: str) -> bool:
    """Whether an element with ``data-testid=name`` is in the HTML."""
    return f'data-testid="{name}"' in page


def text_of(page: str, name: str) -> str:
    """Text content of the first element with ``data-testid=name`` (tags stripped)."""
    match = re.search(rf'data-testid="{re.escape(name)}"[^>]*>(.*?)</', page, re.DOTALL)
    assert match, f"no element with data-testid={name!r}"
    return html.unescape(re.sub(r"<[^>]+>", "", match.group(1))).strip()


async def planned_batch(services: Services, world: World, number: str = "B-100") -> Batch:
    """A PLANNED batch of PARA-500 on PRESS01, created by the operator."""
    return await services.batches.create(
        world.people.operator,
        batch_number=number,
        product_id=world.product.id,
        machine_id=world.machine.id,
        planned_quantity=10_000,
    )


async def running_batch(services: Services, world: World, number: str = "B-100") -> Batch:
    """A RUNNING batch, started by the operator."""
    batch = await planned_batch(services, world, number)
    return await services.batches.start(world.people.operator, batch.id)


async def completed_batch(services: Services, world: World, number: str = "B-100") -> Batch:
    """A COMPLETED batch awaiting the QA decision."""
    batch = await running_batch(services, world, number)
    return await services.batches.complete(world.people.operator, batch.id)


@asynccontextmanager
async def browsing(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """``serving(app)`` with a client that sends a browser's ``Accept`` header."""
    async with serving(app) as client:
        client.headers["Accept"] = BROWSER_ACCEPT
        yield client
