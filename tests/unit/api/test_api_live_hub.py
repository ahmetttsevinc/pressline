"""The WebSocket broadcast hub: filtering by machine, bounded queues, pumping."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from typing import Any

from pressline.api.websocket import LiveHub


def summary(machine_code: str, revolution_id: int) -> dict[str, Any]:
    return {"type": "revolution", "machine_code": machine_code, "revolution_id": revolution_id}


async def test_payloads_reach_only_clients_of_their_machine() -> None:
    hub = LiveHub()
    press1 = hub.subscribe("PRESS01")
    press2 = hub.subscribe("PRESS02")

    hub.publish(summary("PRESS01", 1))

    assert press1.queue.get_nowait() == summary("PRESS01", 1)
    assert press2.queue.empty()


async def test_slow_client_is_dropped_instead_of_blocking() -> None:
    hub = LiveHub(client_queue_size=2)
    slow = hub.subscribe("PRESS01")
    fast = hub.subscribe("PRESS01")

    for revolution_id in range(3):
        hub.publish(summary("PRESS01", revolution_id))
        while not fast.queue.empty():
            fast.queue.get_nowait()

    assert slow.dropped.is_set()
    assert not fast.dropped.is_set()
    assert hub.client_count == 1


async def test_unsubscribe_is_idempotent() -> None:
    hub = LiveHub()
    client = hub.subscribe("PRESS01")

    hub.unsubscribe(client)
    hub.unsubscribe(client)
    hub.publish(summary("PRESS01", 1))

    assert hub.client_count == 0
    assert client.queue.empty()


async def test_pump_publishes_until_the_source_ends() -> None:
    hub = LiveHub()
    client = hub.subscribe("PRESS01")

    async def source() -> AsyncIterator[Mapping[str, Any]]:
        for revolution_id in (1, 2):
            yield summary("PRESS01", revolution_id)
        yield {"type": "something-else"}

    await hub.pump(source())

    assert [client.queue.get_nowait()["revolution_id"] for _ in range(2)] == [1, 2]
    assert client.queue.empty()
