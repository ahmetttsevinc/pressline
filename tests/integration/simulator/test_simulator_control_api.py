"""Control API against a running in-process simulator (httpx ASGI transport)."""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from tests.support.simulator import RunningSimulator, running_simulator, wait_for

from pressline.simulator.control_api import create_control_app
from pressline.simulator.model import MachineState

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
async def sim() -> AsyncIterator[RunningSimulator]:
    async with running_simulator(speed_factor=20.0) as running:
        yield running


@pytest.fixture
async def api(sim: RunningSimulator) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=create_control_app(sim.simulator))
    async with httpx.AsyncClient(transport=transport, base_url="http://simulator") as client:
        yield client
    await sim.simulator.clear_faults()
    await sim.simulator.set_speed(30.0)
    await sim.simulator.start_machine()


def revolution_id(sim: RunningSimulator) -> int:
    rid = sim.status().revolution_id
    return rid if rid is not None else 0


async def test_healthz(api: httpx.AsyncClient) -> None:
    response = await api.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_state_reports_machine_speed_faults_and_revolution(
    sim: RunningSimulator, api: httpx.AsyncClient
) -> None:
    await wait_for(lambda: sim.status().revolution_id is not None)

    body = (await api.get("/state")).json()

    assert body["machine_code"] == "PRESS01"
    assert body["state"] == "RUNNING"
    assert body["rpm"] == 30.0
    assert body["station_count"] == 36
    assert body["faults"] == []
    assert body["revolution_id"] >= 1000


async def test_stop_freezes_the_revolution_counter_and_start_resumes_it(
    sim: RunningSimulator, api: httpx.AsyncClient
) -> None:
    stopped = await api.post("/machine/stop")
    frozen_at = revolution_id(sim)
    # Asserting that nothing happens needs a wait: three revolution periods.
    await asyncio.sleep(3 * sim.simulator.period_s)

    assert stopped.json()["state"] == "STOPPED"
    assert revolution_id(sim) == frozen_at

    published: list[int] = []
    unsubscribe = sim.simulator.add_listener(lambda s: published.append(s.revolution_id))
    try:
        started = await api.post("/machine/start")
        await wait_for(lambda: len(published) >= 1)
    finally:
        unsubscribe()

    assert started.json()["state"] == "RUNNING"
    assert published[0] == frozen_at + 1


@pytest.mark.parametrize("body", [{"rpm": 9.9}, {"rpm": 100.5}, {"rpm": "fast"}, {}])
async def test_speed_outside_10_to_100_is_rejected(
    api: httpx.AsyncClient, body: dict[str, Any]
) -> None:
    response = await api.put("/machine/speed", json=body)

    assert response.status_code == 422


async def test_speed_change_is_applied(sim: RunningSimulator, api: httpx.AsyncClient) -> None:
    response = await api.put("/machine/speed", json={"rpm": 60})

    assert response.status_code == 200
    assert response.json()["rpm"] == 60.0
    assert sim.simulator.period_s == pytest.approx(60 / 60 / 20)


async def test_fault_lifecycle(sim: RunningSimulator, api: httpx.AsyncClient) -> None:
    created = await api.post("/faults", json={"type": "punch_wear", "params": {"station": 7}})
    assert created.status_code == 201
    fault_id = created.json()["fault_id"]

    faults = (await api.get("/state")).json()["faults"]
    assert faults[0]["id"] == fault_id
    assert faults[0]["type"] == "punch_wear"
    assert faults[0]["params"] == {"station": 7, "rate_kn_per_rev": 0.2}

    assert (await api.delete(f"/faults/{fault_id}")).status_code == 204
    assert (await api.delete(f"/faults/{fault_id}")).status_code == 404
    assert sim.status().faults == ()


async def test_clear_all_faults(sim: RunningSimulator, api: httpx.AsyncClient) -> None:
    for body in ({"type": "fill_drift"}, {"type": "noise_burst", "params": {"duration_revs": 500}}):
        assert (await api.post("/faults", json=body)).status_code == 201

    response = await api.delete("/faults")

    assert response.json() == {"removed": 2}
    assert sim.status().faults == ()


@pytest.mark.parametrize(
    "body",
    [
        {"type": "earthquake", "params": {}},
        {"type": "punch_wear"},
        {"type": "punch_wear", "params": {"station": 0}},
        {"type": "punch_wear", "params": {"station": 37}},
        {"type": "punch_wear", "params": {"station": 7, "rate_kn_per_rev": 50}},
        {"type": "punch_wear", "params": {"station": 7, "colour": "red"}},
        {"type": "sticking", "params": {"station": "seven"}},
        {"type": "fill_drift", "params": {"rate_mg_per_rev": 0}},
        {"type": "noise_burst", "params": {"duration_revs": 0}},
        {"type": "data_gap", "params": {"revs": 1000}},
    ],
)
async def test_invalid_fault_is_rejected_with_422(
    sim: RunningSimulator, api: httpx.AsyncClient, body: dict[str, Any]
) -> None:
    response = await api.post("/faults", json=body)

    assert response.status_code == 422
    assert sim.status().faults == ()


async def test_data_gap_skips_revolution_ids(sim: RunningSimulator, api: httpx.AsyncClient) -> None:
    published: list[int] = []
    unsubscribe = sim.simulator.add_listener(lambda s: published.append(s.revolution_id))
    try:
        await wait_for(lambda: len(published) >= 1)
        await api.post("/faults", json={"type": "data_gap", "params": {"revs": 3}})
        await wait_for(lambda: sim.status().faults == ())
        count_after_gap = len(published)
        await wait_for(lambda: len(published) > count_after_gap)
    finally:
        unsubscribe()

    steps = [b - a for a, b in itertools.pairwise(published)]
    assert sorted(steps)[-1] == 4
    assert steps.count(4) == 1
    assert all(step == 1 for step in steps if step != 4)


async def test_ejection_trip_puts_the_machine_into_fault_until_faults_are_cleared(
    sim: RunningSimulator, api: httpx.AsyncClient
) -> None:
    body = {"type": "sticking", "params": {"station": 12, "rate_n_per_rev": 100}}
    assert (await api.post("/faults", json=body)).status_code == 201

    await wait_for(lambda: sim.simulator.state is MachineState.FAULT)
    tripped_at = revolution_id(sim)
    await asyncio.sleep(3 * sim.simulator.period_s)
    assert (await api.get("/state")).json()["state"] == "FAULT"
    assert revolution_id(sim) == tripped_at

    cleared = await api.delete("/faults")
    await wait_for(lambda: revolution_id(sim) > tripped_at)
    assert cleared.status_code == 200
    assert sim.simulator.state is MachineState.RUNNING
