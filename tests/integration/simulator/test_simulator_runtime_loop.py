"""Revolution scheduling and the control API served over real HTTP."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator

import httpx
import pytest
from tests.support.simulator import RunningSimulator, running_simulator, wait_for

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
async def sim() -> AsyncIterator[RunningSimulator]:
    async with running_simulator(speed_factor=20.0, control_api=True) as running:
        yield running


async def test_revolutions_follow_the_period_without_drift(sim: RunningSimulator) -> None:
    arrivals: list[tuple[int, float]] = []
    unsubscribe = sim.simulator.add_listener(
        lambda s: arrivals.append((s.revolution_id, time.monotonic()))
    )
    try:
        await wait_for(lambda: len(arrivals) >= 16)
    finally:
        unsubscribe()

    ids = [rid for rid, _ in arrivals]
    mean_interval = (arrivals[-1][1] - arrivals[0][1]) / (len(arrivals) - 1)
    assert ids == list(range(ids[0], ids[0] + len(ids)))
    assert mean_interval == pytest.approx(sim.simulator.period_s, rel=0.05)


async def test_control_api_is_served_over_http(sim: RunningSimulator) -> None:
    assert sim.control_url is not None
    async with httpx.AsyncClient(base_url=sim.control_url) as client:
        health = await client.get("/healthz")
        state = await client.get("/state")

    assert health.status_code == 200
    assert state.json()["state"] == "RUNNING"
