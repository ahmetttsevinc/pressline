"""The OPC UA server, read with a real asyncua client against an in-process simulator."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Callable
from datetime import datetime

import pytest
from asyncua import ua
from asyncua.client.client import Client
from asyncua.common.node import Node
from tests.support.simulator import RunningSimulator, running_simulator, wait_for

from pressline.simulator.model import MachineState, RevolutionSample

pytestmark = pytest.mark.integration

ARRAYS = ("PreForceKn", "MainForceKn", "EjectionForceN", "WeightMg")


@pytest.fixture(scope="module")
async def sim() -> AsyncIterator[RunningSimulator]:
    async with running_simulator(speed_factor=20.0) as running:
        yield running


@pytest.fixture
async def client(sim: RunningSimulator) -> AsyncIterator[Client]:
    client = Client(sim.opcua_endpoint)
    async with client:
        yield client


async def node(client: Client, namespace_uri: str, *path: str) -> Node:
    """Resolve ``Objects/<path>`` by browse names in the simulator namespace."""
    ns = await client.get_namespace_index(namespace_uri)
    return await client.nodes.objects.get_child([f"{ns}:{name}" for name in path])


async def test_address_space_matches_the_specification(
    sim: RunningSimulator, client: Client
) -> None:
    uri = sim.namespace_uri
    expected: dict[tuple[str, ...], ua.VariantType] = {
        ("State",): ua.VariantType.String,
        ("TurretSpeedRpm",): ua.VariantType.Double,
        ("StationCount",): ua.VariantType.UInt16,
        ("LastRevolution", "RevolutionId"): ua.VariantType.UInt64,
        ("LastRevolution", "Timestamp"): ua.VariantType.DateTime,
        **{("LastRevolution", name): ua.VariantType.Double for name in ARRAYS},
    }
    for path, variant_type in expected.items():
        variable = await node(client, uri, "Press01", *path)
        assert await variable.read_data_type_as_variant_type() == variant_type, path

    assert await (await node(client, uri, "Press01", "StationCount")).read_value() == 36
    assert await (await node(client, uri, "Press01", "State")).read_value() == "RUNNING"
    assert await (await node(client, uri, "Press01", "TurretSpeedRpm")).read_value() == 30.0
    for name in ARRAYS:
        values = await (await node(client, uri, "Press01", "LastRevolution", name)).read_value()
        assert len(values) == 36


async def test_string_node_ids_mirror_the_browse_path(
    sim: RunningSimulator, client: Client
) -> None:
    ns = await client.get_namespace_index(sim.namespace_uri)
    await wait_for(lambda: sim.status().revolution_id is not None)

    value = await client.get_node(f"ns={ns};s=Press01.LastRevolution.RevolutionId").read_value()

    assert value >= 1000


async def test_revolution_id_increases_and_sibling_arrays_belong_to_it(
    sim: RunningSimulator, client: Client
) -> None:
    published: dict[int, RevolutionSample] = {}
    unsubscribe = sim.simulator.add_listener(lambda s: published.__setitem__(s.revolution_id, s))
    uri = sim.namespace_uri
    rev_node = await node(client, uri, "Press01", "LastRevolution", "RevolutionId")
    ts_node = await node(client, uri, "Press01", "LastRevolution", "Timestamp")
    array_nodes = [await node(client, uri, "Press01", "LastRevolution", n) for n in ARRAYS]

    def newer_than(revolution: int) -> Callable[[], bool]:
        return lambda: max(published, default=0) > revolution

    seen: list[int] = []
    consistent = 0
    deadline = time.monotonic() + 5.0
    try:
        while consistent < 5 and time.monotonic() < deadline:
            before = await rev_node.read_value()
            values = [await n.read_value() for n in array_nodes]
            ts: datetime = await ts_node.read_value()
            after = await rev_node.read_value()
            seen.append(before)
            if before == after and before in published:
                sample = published[before]
                expected = [
                    sample.pre_force_kn,
                    sample.main_force_kn,
                    sample.ejection_force_n,
                    sample.weight_mg,
                ]
                assert [tuple(v) for v in values] == expected
                assert ts.replace(tzinfo=sample.ts.tzinfo) == sample.ts
                consistent += 1
            await wait_for(newer_than(before), within=2.0)
    finally:
        unsubscribe()

    assert consistent >= 5
    assert seen == sorted(seen)
    assert len(set(seen)) == len(seen)


async def test_state_and_speed_nodes_follow_the_machine(
    sim: RunningSimulator, client: Client
) -> None:
    state = await node(client, sim.namespace_uri, "Press01", "State")
    rpm = await node(client, sim.namespace_uri, "Press01", "TurretSpeedRpm")
    try:
        await sim.simulator.stop_machine()
        assert await state.read_value() == MachineState.STOPPED.value
        await sim.simulator.set_speed(45.0)
        assert await rpm.read_value() == 45.0
    finally:
        await sim.simulator.set_speed(30.0)
        await sim.simulator.start_machine()
    assert await state.read_value() == MachineState.RUNNING.value


async def test_server_restarts_on_the_same_port(sim: RunningSimulator) -> None:
    async with Client(sim.opcua_endpoint) as first:
        count = await node(first, sim.namespace_uri, "Press01", "StationCount")
        assert await count.read_value() == 36

    await sim.restart_opcua_server()
    restarted_at = sim.status().revolution_id or 0
    await wait_for(lambda: (sim.status().revolution_id or 0) > restarted_at, within=3.0)

    async with Client(sim.opcua_endpoint) as second:
        rev = await node(second, sim.namespace_uri, "Press01", "LastRevolution", "RevolutionId")
        assert await rev.read_value() > restarted_at
    assert sim.simulator.opcua_running
