"""Demo mode: the allowlisting proxy to the simulator control API."""

from __future__ import annotations

from dataclasses import replace

import httpx
import pytest
from tests.integration.api.api_helpers import AppFactory, FakeSimulator, World, csrf, login, serving
from tests.support.simulator import running_simulator

from pressline.api.app import AppOptions, create_app
from pressline.config import Settings
from pressline.simulator.control_api import create_control_app

FAULTS_URL = "/api/v1/demo/faults"


async def test_state_is_proxied_for_any_logged_in_user(
    client: httpx.AsyncClient, world: World
) -> None:
    await login(client, "admin")

    response = await client.get("/api/v1/demo/state")

    assert response.status_code == 200
    assert response.json() == {
        "machine_code": "PRESS01",
        "state": "RUNNING",
        "rpm": 30.0,
        "station_count": 36,
        "revolution_id": 1234,
        "faults": [],
    }


@pytest.mark.parametrize("username", ["operator", "qa", "admin"])
async def test_allowlisted_fault_is_forwarded_with_defaults(
    client: httpx.AsyncClient, fake_simulator: FakeSimulator, world: World, username: str
) -> None:
    token = await login(client, username)

    response = await client.post(
        FAULTS_URL, json={"type": "punch_wear", "params": {"station": 7}}, headers=csrf(token)
    )

    assert response.status_code == 201
    assert response.json() == {"fault_id": 1}
    assert fake_simulator.requests == [
        (
            "POST",
            "/faults",
            {"type": "punch_wear", "params": {"station": 7, "rate_kn_per_rev": 0.2}},
        )
    ]


@pytest.mark.parametrize(
    "body",
    [
        {"type": "shutdown", "params": {}},
        {"type": "punch_wear", "params": {"station": 37}},
        {"type": "punch_wear", "params": {"station": 7, "rate_kn_per_rev": 5.0}},
        {"type": "fill_drift", "params": {"rate_mg_per_rev": 0.0}},
        {"type": "noise_burst", "params": {"duration_revs": 1000}},
        {"type": "data_gap", "params": {"revs": 5, "extra": 1}},
        ["punch_wear"],
    ],
)
async def test_anything_outside_the_allowlist_is_rejected_with_400(
    client: httpx.AsyncClient, fake_simulator: FakeSimulator, world: World, body: object
) -> None:
    token = await login(client, "operator")

    response = await client.post(FAULTS_URL, json=body, headers=csrf(token))

    assert response.status_code == 400
    assert response.json()["type"] == "urn:pressline:problem:demo-request-rejected"
    assert fake_simulator.requests == []


async def test_faults_are_cleared_and_speed_is_set(
    client: httpx.AsyncClient, fake_simulator: FakeSimulator, world: World
) -> None:
    token = await login(client, "qa")

    cleared = await client.delete(FAULTS_URL, headers=csrf(token))
    speed = await client.put("/api/v1/demo/speed", json={"rpm": 60}, headers=csrf(token))
    too_fast = await client.put("/api/v1/demo/speed", json={"rpm": 500}, headers=csrf(token))

    assert cleared.json() == {"removed": 2}
    assert speed.json()["rpm"] == 60.0
    assert too_fast.status_code == 400
    assert fake_simulator.requests == [
        ("DELETE", "/faults", None),
        ("PUT", "/machine/speed", {"rpm": 60.0}),
    ]


async def test_demo_writes_need_login_and_csrf_token(
    client: httpx.AsyncClient, fake_simulator: FakeSimulator, world: World
) -> None:
    anonymous = await client.post(FAULTS_URL, json={"type": "data_gap"})
    await login(client, "operator")
    without_token = await client.post(FAULTS_URL, json={"type": "data_gap"})

    assert anonymous.status_code == 401
    assert without_token.status_code == 403
    assert fake_simulator.requests == []


async def test_demo_routes_do_not_exist_outside_demo_mode(
    make_app: AppFactory, world: World
) -> None:
    async with serving(make_app(demo_mode=False)) as client:
        await login(client, "operator")
        response = await client.get("/api/v1/demo/state")

    assert response.status_code == 404


async def test_fault_injection_is_rate_limited(client: httpx.AsyncClient, world: World) -> None:
    token = await login(client, "operator")

    statuses = [
        (await client.post(FAULTS_URL, json={"type": "data_gap"}, headers=csrf(token))).status_code
        for _ in range(7)
    ]

    assert statuses == [201] * 6 + [429]


async def test_unreachable_simulator_is_503_and_errors_are_502(
    client: httpx.AsyncClient, fake_simulator: FakeSimulator, world: World
) -> None:
    await login(client, "operator")
    fake_simulator.unreachable = True
    unreachable = await client.get("/api/v1/demo/state")
    fake_simulator.unreachable = False
    fake_simulator.responses["GET /state"] = (500, {"detail": "boom"})
    failing = await client.get("/api/v1/demo/state")
    fake_simulator.responses["GET /state"] = (200, {"unexpected": True})
    garbled = await client.get("/api/v1/demo/state")

    assert unreachable.status_code == 503
    assert unreachable.json()["type"] == "urn:pressline:problem:simulator-unavailable"
    assert failing.status_code == 502
    assert garbled.status_code == 502


async def test_proxy_drives_the_real_simulator_control_api(
    api_settings: Settings, app_options: AppOptions, world: World
) -> None:
    async with running_simulator(speed_factor=20.0) as sim:
        transport = httpx.ASGITransport(app=create_control_app(sim.simulator))
        app = create_app(api_settings, replace(app_options, simulator_transport=transport))
        async with serving(app) as client:
            token = await login(client, "operator")
            created = await client.post(
                FAULTS_URL,
                json={"type": "sticking", "params": {"station": 12}},
                headers=csrf(token),
            )
            state = (await client.get("/api/v1/demo/state")).json()
            cleared = await client.delete(FAULTS_URL, headers=csrf(token))

    assert created.status_code == 201
    assert [fault["type"] for fault in state["faults"]] == ["sticking"]
    assert state["faults"][0]["params"] == {"station": 12, "rate_n_per_rev": 10.0}
    assert cleared.json() == {"removed": 1}
