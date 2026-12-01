"""The demo control panel: presets through the allowlist, simulator failures, rate limit."""

from __future__ import annotations

import httpx
from tests.integration.api.api_helpers import AppFactory, FakeSimulator, World
from tests.integration.web.web_helpers import HTMX, browsing, has_testid, text_of, web_login


async def test_punch_wear_preset_reaches_the_simulator_through_the_allowlist(
    client: httpx.AsyncClient, fake_simulator: FakeSimulator, world: World
) -> None:
    token = await web_login(client, "operator")

    response = await client.post(
        "/demo/faults", data={"csrf_token": token, "fault": "punch_wear"}, headers=HTMX
    )

    assert response.status_code == 200
    assert (
        "POST",
        "/faults",
        {"type": "punch_wear", "params": {"station": 7, "rate_kn_per_rev": 0.2}},
    ) in (fake_simulator.requests)
    message = text_of(response.text, "flash-message")
    assert message.startswith("Simulate punch wear (station 7): injected.")
    assert "STATION_DEVIATION" in message
    assert 'id="demo-state"' in response.text
    assert 'hx-swap-oob="true"' in response.text


async def test_unknown_preset_is_not_sent(
    client: httpx.AsyncClient, fake_simulator: FakeSimulator, world: World
) -> None:
    token = await web_login(client, "qa")

    response = await client.post(
        "/demo/faults", data={"csrf_token": token, "fault": "meltdown"}, headers=HTMX
    )

    assert "Unknown fault" in text_of(response.text, "flash-message")
    assert all(method == "GET" for method, _path, _body in fake_simulator.requests)


async def test_state_clear_and_speed(
    client: httpx.AsyncClient, fake_simulator: FakeSimulator, world: World
) -> None:
    token = await web_login(client, "operator")

    state = await client.get("/partials/demo", headers=HTMX)
    cleared = await client.post("/demo/faults/clear", data={"csrf_token": token}, headers=HTMX)
    speed = await client.post("/demo/speed", data={"csrf_token": token, "rpm": "60"}, headers=HTMX)

    assert text_of(state.text, "demo-machine-state") == "RUNNING"
    assert has_testid(state.text, "demo-no-faults")
    assert "Cleared 2 fault(s)." in text_of(cleared.text, "flash-message")
    assert "Turret speed set to 60 rpm." in text_of(speed.text, "flash-message")
    assert ("PUT", "/machine/speed", {"rpm": 60.0}) in fake_simulator.requests


async def test_unreachable_simulator_is_reported_in_the_panel(
    client: httpx.AsyncClient, fake_simulator: FakeSimulator, world: World
) -> None:
    token = await web_login(client, "operator")
    fake_simulator.unreachable = True

    state = await client.get("/partials/demo", headers=HTMX)
    response = await client.post(
        "/demo/faults", data={"csrf_token": token, "fault": "data_gap"}, headers=HTMX
    )

    assert has_testid(state.text, "demo-unreachable")
    assert response.status_code == 200
    assert "cannot be reached" in text_of(response.text, "flash-message")


async def test_rate_limit_is_reported_in_the_panel(
    client: httpx.AsyncClient, fake_simulator: FakeSimulator, world: World
) -> None:
    token = await web_login(client, "operator")
    for _ in range(6):
        await client.post(
            "/demo/faults", data={"csrf_token": token, "fault": "noise_burst"}, headers=HTMX
        )

    response = await client.post(
        "/demo/faults", data={"csrf_token": token, "fault": "noise_burst"}, headers=HTMX
    )

    assert response.status_code == 200
    assert "Please wait" in text_of(response.text, "flash-message")
    injected = [r for r in fake_simulator.requests if r[0] == "POST"]
    assert len(injected) == 6


async def test_panel_without_htmx_redirects_with_a_notice(
    client: httpx.AsyncClient, world: World
) -> None:
    token = await web_login(client, "operator")

    response = await client.post("/demo/faults", data={"csrf_token": token, "fault": "data_gap"})
    page = await client.get("/")

    assert response.status_code == 303
    assert "Data gap: injected." in page.text


async def test_demo_routes_do_not_exist_outside_demo_mode(
    make_app: AppFactory, world: World
) -> None:
    async with browsing(make_app(demo_mode=False)) as client:
        token = await web_login(client, "operator")
        page = (await client.get("/")).text
        response = await client.post(
            "/demo/faults", data={"csrf_token": token, "fault": "punch_wear"}
        )

    assert not has_testid(page, "demo-panel")
    assert not has_testid(page, "welcome-banner")
    assert response.status_code == 404
