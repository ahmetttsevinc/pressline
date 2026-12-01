"""PgEventPublisher and PgListener: transactional NOTIFY delivery and reconnects."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from pressline.persistence.db import asyncpg_dsn
from pressline.persistence.notify import MAX_PAYLOAD_BYTES, NotifyPayloadTooLargeError, PgListener
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory

CHANNEL = "pressline_test"
TIMEOUT = 10.0


@pytest.fixture
async def listener(database_url: str) -> AsyncIterator[PgListener]:
    listener = PgListener(
        asyncpg_dsn(database_url),
        CHANNEL,
        reconnect_initial_delay=0.05,
        application_name="pressline-test-listener",
    )
    await listener.start()
    await asyncio.wait_for(listener.wait_connected(), TIMEOUT)
    yield listener
    await listener.stop()


async def _publish(uow_factory: SqlAlchemyUnitOfWorkFactory, payload: dict[str, Any]) -> None:
    async with uow_factory() as uow:
        await uow.events.publish(CHANNEL, payload)
        await uow.commit()


async def _next(payloads: AsyncIterator[dict[str, Any]]) -> dict[str, Any]:
    return await asyncio.wait_for(anext(payloads), timeout=TIMEOUT)


async def test_payload_is_delivered_on_commit_only(
    uow_factory: SqlAlchemyUnitOfWorkFactory, listener: PgListener
) -> None:
    payloads = listener.payloads()
    async with uow_factory() as pending:
        await pending.events.publish(CHANNEL, {"event": "pending"})
        # A later, committed notification overtakes the uncommitted one ...
        await _publish(uow_factory, {"event": "committed"})
        assert await _next(payloads) == {"event": "committed"}
        await pending.commit()
    # ... which arrives only once its own transaction commits.
    assert await _next(payloads) == {"event": "pending"}


async def test_payload_is_dropped_on_rollback(
    uow_factory: SqlAlchemyUnitOfWorkFactory, listener: PgListener
) -> None:
    payloads = listener.payloads()
    async with uow_factory() as uow:
        await uow.events.publish(CHANNEL, {"event": "rolled back"})
        await uow.rollback()
    await _publish(uow_factory, {"event": "marker"})
    assert await _next(payloads) == {"event": "marker"}, "the rolled back payload never arrives"


async def test_payload_size_limit(uow_factory: SqlAlchemyUnitOfWorkFactory) -> None:
    async with uow_factory() as uow:
        with pytest.raises(NotifyPayloadTooLargeError, match="must stay below 8000"):
            await uow.events.publish(CHANNEL, {"blob": "x" * MAX_PAYLOAD_BYTES})
        # Multi-byte characters count in bytes, not characters.
        with pytest.raises(NotifyPayloadTooLargeError):
            await uow.events.publish(CHANNEL, {"blob": "€" * (MAX_PAYLOAD_BYTES // 3)})
        await uow.events.publish(CHANNEL, {"blob": "x" * (MAX_PAYLOAD_BYTES - 20)})


async def test_listener_reconnects_after_connection_loss(
    uow_factory: SqlAlchemyUnitOfWorkFactory, listener: PgListener, clean_db: AsyncEngine
) -> None:
    payloads = listener.payloads()
    async with clean_db.connect() as connection:
        terminated = await connection.scalar(
            text(
                "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity"
                " WHERE application_name = 'pressline-test-listener'"
            )
        )
    assert terminated == 1

    # Notifications sent while disconnected are lost by design, so keep
    # publishing until one gets through the new connection.
    async def publish_until_received() -> dict[str, Any]:
        receiving = asyncio.ensure_future(anext(payloads))
        while not receiving.done():
            await _publish(uow_factory, {"event": "after reconnect"})
            await asyncio.wait({receiving}, timeout=0.1)
        return receiving.result()

    assert await asyncio.wait_for(publish_until_received(), TIMEOUT) == {"event": "after reconnect"}
    assert listener.is_connected


async def test_stop_ends_iteration(database_url: str) -> None:
    listener = PgListener(asyncpg_dsn(database_url), CHANNEL)
    await listener.start()
    await asyncio.wait_for(listener.wait_connected(), TIMEOUT)
    await listener.stop()
    assert [payload async for payload in listener.payloads()] == []
    assert not listener.is_connected
    with pytest.raises(RuntimeError, match="only be started once"):
        await listener.start()


async def test_listener_ignores_non_json_payloads(
    clean_db: AsyncEngine, listener: PgListener, uow_factory: SqlAlchemyUnitOfWorkFactory
) -> None:
    payloads = listener.payloads()
    async with clean_db.begin() as connection:
        await connection.execute(text(f"NOTIFY {CHANNEL}, 'not json'"))
        await connection.execute(text(f"NOTIFY {CHANNEL}, '[1, 2]'"))
    await _publish(uow_factory, {"event": "valid"})
    assert await _next(payloads) == {"event": "valid"}
