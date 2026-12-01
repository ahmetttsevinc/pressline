"""AuditService against PostgreSQL: atomic appends, concurrency, paging, tamper detection."""

from __future__ import annotations

import asyncio
from datetime import timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tests.integration.services.service_helpers import T0, People, audit_entries

from pressline.audit import chain
from pressline.audit.service import AuditAction, AuditService, EntityType
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory
from pressline.ports.clock import FixedClock


async def _append(
    audit: AuditService, uow_factory: SqlAlchemyUnitOfWorkFactory, index: int
) -> None:
    async with uow_factory() as uow:
        await audit.append(
            uow,
            actor=None,
            action=AuditAction.PRODUCT_UPDATED,
            entity_type=EntityType.PRODUCT,
            entity_id=index,
            payload={"index": index, "weight": 500.0 + index / 10},
        )
        await uow.commit()


async def test_append_commits_with_the_business_change_and_chains_entries(
    uow_factory: SqlAlchemyUnitOfWorkFactory, audit: AuditService, people: People
) -> None:
    for index in range(3):
        await _append(audit, uow_factory, index)

    entries = await audit_entries(uow_factory)
    assert [entry.payload["index"] for entry in entries] == [0, 1, 2]
    assert entries[0].prev_hash == chain.GENESIS_HASH
    assert entries[1].prev_hash == entries[0].hash
    assert entries[0].actor_label == "system"
    assert entries[0].ts == T0
    assert (await audit.verify(uow_factory)).ok


async def test_append_is_rolled_back_with_its_unit_of_work(
    uow_factory: SqlAlchemyUnitOfWorkFactory, audit: AuditService, people: People
) -> None:
    async with uow_factory() as uow:
        await uow.users.set_active(people.qa.id, is_active=False)
        await audit.append(
            uow,
            actor=people.admin,
            action=AuditAction.USER_DEACTIVATED,
            entity_type=EntityType.USER,
            entity_id=people.qa.id,
            payload={},
        )
        # Leaving the block without commit: neither change nor entry persists.

    assert await audit_entries(uow_factory) == []
    async with uow_factory() as uow:
        assert (await uow.users.get(people.qa.id)).is_active  # type: ignore[union-attr]


async def test_append_uses_actor_username_and_given_timestamp(
    uow_factory: SqlAlchemyUnitOfWorkFactory, audit: AuditService, people: People
) -> None:
    at = T0 + timedelta(hours=1)
    async with uow_factory() as uow:
        entry = await audit.append(
            uow,
            actor=people.operator,
            action=AuditAction.BATCH_STARTED,
            entity_type=EntityType.BATCH,
            entity_id="7",
            payload={"n": 1},
            at=at,
        )
        await uow.commit()

    assert entry.actor_user_id == people.operator.id
    assert entry.actor_label == "operator"
    assert entry.ts == at
    assert await audit_entries(uow_factory) == [entry]


async def test_concurrent_audit_appends_produce_single_chain(
    uow_factory: SqlAlchemyUnitOfWorkFactory, audit: AuditService
) -> None:
    await asyncio.gather(*(_append(audit, uow_factory, index) for index in range(20)))

    entries = await audit_entries(uow_factory)
    result = await audit.verify(uow_factory)
    assert len(entries) == 20
    assert sorted(entry.payload["index"] for entry in entries) == list(range(20))
    # A fork would show up as two entries sharing one predecessor.
    assert len({entry.prev_hash for entry in entries}) == 20
    assert result.ok
    assert result.checked == 20


async def test_verify_reads_the_chain_in_pages(uow_factory: SqlAlchemyUnitOfWorkFactory) -> None:
    paged = AuditService(FixedClock(T0), verify_page_size=3)
    for index in range(10):
        await _append(paged, uow_factory, index)

    result = await paged.verify(uow_factory)

    assert result.ok
    assert result.checked == 10
    assert result.last_hash == (await audit_entries(uow_factory))[-1].hash


async def test_verify_of_an_empty_chain_is_ok(
    uow_factory: SqlAlchemyUnitOfWorkFactory, audit: AuditService
) -> None:
    result = await audit.verify(uow_factory)
    assert result.ok
    assert result.checked == 0


async def test_tampered_audit_row_detected_by_service_verify(
    uow_factory: SqlAlchemyUnitOfWorkFactory, audit: AuditService, clean_db: AsyncEngine
) -> None:
    paged = AuditService(FixedClock(T0), verify_page_size=2)
    for index in range(6):
        await _append(paged, uow_factory, index)
    victim = (await audit_entries(uow_factory))[3]

    # A superuser bypasses the append-only trigger, as a malicious DBA would.
    async with clean_db.begin() as connection:
        await connection.execute(text("SET LOCAL session_replication_role = replica"))
        await connection.execute(
            text("UPDATE audit_log SET payload = payload || '{\"weight\": 1.0}' WHERE id = :id"),
            {"id": victim.id},
        )

    for service in (audit, paged):
        result = await service.verify(uow_factory)
        assert not result.ok
        assert result.first_broken_id == victim.id
        assert result.checked == 4
        assert result.reason == "stored hash does not match the entry content"
