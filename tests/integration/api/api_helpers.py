"""Constants, fakes and helpers of the API tests (fixtures are in ``conftest.py``)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import httpx
from fastapi import FastAPI
from tests.integration.services.service_helpers import PASSWORDS, STATIONS, T0, People

from pressline.domain.models import (
    Machine,
    Product,
    RevolutionRecord,
    SourceKind,
    TabletMeasurement,
    User,
)

BASE_URL = "http://testserver"
SIMULATOR_URL = "http://simulator.test"
BASELINE = 5
PROBLEM_JSON = "application/problem+json"

AppFactory = Callable[..., FastAPI]
"""``make_app(**settings_changes)``: build an app with changed top-level settings."""


@dataclass(frozen=True, slots=True)
class World:
    """Committed master data every API test starts with."""

    people: People
    machine: Machine
    product: Product

    def user(self, username: str) -> User:
        """The seeded user with this username."""
        found: User = getattr(self.people, username)
        return found


class ManualMonotonic:
    """A monotonic clock that only moves when told to."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        """Move the clock forward."""
        self.now += seconds


@dataclass
class FakeSimulator:
    """Scripted simulator control API: records requests, answers from ``responses``.

    ``responses`` maps ``"METHOD /path"`` to ``(status, json body)``; set
    ``unreachable`` to make every request fail with a connection error.
    """

    requests: list[tuple[str, str, Any]] = field(default_factory=list)
    responses: dict[str, tuple[int, Any]] = field(default_factory=dict)
    unreachable: bool = False

    def __post_init__(self) -> None:
        state = {
            "machine_code": "PRESS01",
            "state": "RUNNING",
            "rpm": 30.0,
            "speed_factor": 1.0,
            "station_count": STATIONS,
            "revolution_id": 1234,
            "faults": [],
        }
        self.responses.update(
            {
                "GET /state": (200, state),
                "POST /faults": (201, {"fault_id": 1}),
                "DELETE /faults": (200, {"removed": 2}),
                "PUT /machine/speed": (200, {**state, "rpm": 60.0}),
            }
        )

    def handle(self, request: httpx.Request) -> httpx.Response:
        """``httpx.MockTransport`` handler."""
        if self.unreachable:
            raise httpx.ConnectError("connection refused", request=request)
        body = json.loads(request.content) if request.content else None
        self.requests.append((request.method, request.url.path, body))
        status, payload = self.responses.get(
            f"{request.method} {request.url.path}", (404, {"detail": "Not Found"})
        )
        return httpx.Response(status, json=payload)


def csrf(token: str) -> dict[str, str]:
    """Headers carrying the CSRF token."""
    return {"X-CSRF-Token": token}


async def login(client: httpx.AsyncClient, username: str, password: str | None = None) -> str:
    """Log ``username`` in (session cookie kept by ``client``) and return the CSRF token."""
    response = await client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password or PASSWORDS[username]},
    )
    assert response.status_code == 200, response.text
    token: str = response.json()["csrf_token"]
    return token


@asynccontextmanager
async def serving(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """Run ``app``'s lifespan and yield a client talking to it in-process."""
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE_URL) as client,
    ):
        yield client


def revolution(revolution_id: int, *, stations: int = STATIONS) -> RevolutionRecord:
    return RevolutionRecord(
        machine_code="PRESS01",
        revolution_id=revolution_id,
        ts=T0 + timedelta(seconds=2 * revolution_id),
        turret_speed_rpm=30.0,
        source=SourceKind.REST,
        measurements=tuple(
            TabletMeasurement(
                station=station,
                pre_force_kn=3.0,
                main_force_kn=20.0,
                ejection_force_n=350.0,
                weight_mg=499.0 + station % 3,
            )
            for station in range(1, stations + 1)
        ),
    )


def as_json(record: RevolutionRecord) -> dict[str, Any]:
    return {
        "machine_code": record.machine_code,
        "revolution_id": record.revolution_id,
        "ts": record.ts.isoformat(),
        "turret_speed_rpm": record.turret_speed_rpm,
        "measurements": [
            {
                "station": m.station,
                "pre_force_kn": m.pre_force_kn,
                "main_force_kn": m.main_force_kn,
                "ejection_force_n": m.ejection_force_n,
                "weight_mg": m.weight_mg,
            }
            for m in record.measurements
        ],
    }
