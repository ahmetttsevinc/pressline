"""AuditRepository, the append-only triggers, truncate_all and SignatureRepository.

Hashes here are stand-ins (sha256 of the id); the real chain lives in
``pressline.audit.chain`` and has its own tests. The repository only has to
store and return entries faithfully.
"""

from __future__ import annotations

import asyncio
import hashlib
import itertools
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from pressline.domain.errors import ConflictError
from pressline.domain.models import AuditEntry, Batch, SignatureMeaning, User
from pressline.persistence.maintenance import truncate_all
from pressline.persistence.uow import SqlAlchemyUnitOfWork, SqlAlchemyUnitOfWorkFactory

GENESIS = "0" * 64
TS = datetime(2026, 3, 2, 8, 15, 30, 123456, tzinfo=UTC)
PAYLOAD: dict[str, Any] = {
    "before": {"name": "Paracetamol 500 mg", "weight_usl_mg": 525.0},
    "after": {"name": "Paracetamöl 500 mg, Größe L", "weight_usl_mg": 524.75},
    "rows": [1, 2.5, -0.001, 1e-07, 12345678901234567],
    "flags": {"approved": True, "comment": None, "tags": []},
}


def _fake_hash(seed: object) -> str:
    return hashlib.sha256(str(seed).encode()).hexdigest()


async def _append(
    uow: SqlAlchemyUnitOfWork,
    *,
    entity_type: str = "product",
    entity_id: str = "1",
    payload: dict[str, Any] | None = None,
    ts: datetime = TS,
) -> AuditEntry:
    await uow.audit.lock_chain()
    head = await uow.audit.last()
    entry_id = await uow.audit.next_id()
    entry = AuditEntry(
        id=entry_id,
        ts=ts,
        actor_user_id=None,
        actor_label="system",
        action=f"{entity_type}.update",
        entity_type=entity_type,
        entity_id=entity_id,
        payload=PAYLOAD if payload is None else payload,
        prev_hash=GENESIS if head is None else head.hash,
        hash=_fake_hash(entry_id),
    )
    await uow.audit.add(entry)
    return entry


async def test_entries_round_trip_unchanged(uow_factory: SqlAlchemyUnitOfWorkFactory) -> None:
    async with uow_factory() as uow:
        first = await _append(uow)
        second = await _append(uow, ts=TS + timedelta(microseconds=1))
        await uow.commit()

    async with uow_factory() as uow:
        assert await uow.audit.last() == second
        assert await uow.audit.list_ascending() == [first, second]

    assert second.prev_hash == first.hash
    assert first.ts == TS
    assert first.ts.utcoffset() == timedelta(0)
    assert first.payload == PAYLOAD


async def test_next_id_reserves_increasing_ids(uow_factory: SqlAlchemyUnitOfWorkFactory) -> None:
    async with uow_factory() as uow:
        assert await uow.audit.last() is None
        reserved = [await uow.audit.next_id() for _ in range(3)]
        await uow.commit()
    assert reserved == sorted(reserved)
    assert len(set(reserved)) == 3


async def test_add_rejects_non_utc_offsets(uow_factory: SqlAlchemyUnitOfWorkFactory) -> None:
    berlin_summer = timezone(timedelta(hours=2))
    async with uow_factory() as uow:
        with pytest.raises(ValueError, match="must be UTC"):
            await _append(uow, ts=TS.astimezone(berlin_summer))


async def test_list_filters_and_pages_newest_first(
    uow_factory: SqlAlchemyUnitOfWorkFactory,
) -> None:
    async with uow_factory() as uow:
        product_1 = await _append(uow, entity_type="product", entity_id="1")
        batch_1 = await _append(uow, entity_type="batch", entity_id="1")
        product_2 = await _append(uow, entity_type="product", entity_id="2")
        await uow.commit()

        assert await uow.audit.list() == [product_2, batch_1, product_1]
        assert await uow.audit.list(entity_type="product") == [product_2, product_1]
        assert await uow.audit.list(entity_type="product", entity_id="1") == [product_1]
        assert await uow.audit.list(before_id=product_2.id, limit=1) == [batch_1]
        assert await uow.audit.list_ascending(after_id=product_1.id, limit=1) == [batch_1]


async def test_concurrent_appends_under_the_chain_lock_form_one_chain(
    uow_factory: SqlAlchemyUnitOfWorkFactory,
) -> None:
    async def append_one(index: int) -> None:
        async with uow_factory() as uow:
            await _append(uow, entity_id=str(index))
            await uow.commit()

    await asyncio.gather(*(append_one(index) for index in range(20)))

    async with uow_factory() as uow:
        entries = await uow.audit.list_ascending()
    assert len(entries) == 20
    assert entries[0].prev_hash == GENESIS
    for previous, current in itertools.pairwise(entries):
        assert current.prev_hash == previous.hash, f"chain forks at entry {current.id}"


async def test_audit_log_update_is_rejected_by_trigger(
    uow_factory: SqlAlchemyUnitOfWorkFactory, clean_db: AsyncEngine
) -> None:
    async with uow_factory() as uow:
        await _append(uow)
        await uow.commit()

    with pytest.raises(DBAPIError, match="audit_log is append-only: UPDATE is not allowed"):
        async with clean_db.begin() as connection:
            await connection.execute(text("UPDATE audit_log SET actor_label = 'mallory'"))


async def test_audit_log_delete_is_rejected_by_trigger(
    uow_factory: SqlAlchemyUnitOfWorkFactory, clean_db: AsyncEngine
) -> None:
    async with uow_factory() as uow:
        await _append(uow)
        await uow.commit()

    with pytest.raises(DBAPIError, match="audit_log is append-only: DELETE is not allowed"):
        async with clean_db.begin() as connection:
            await connection.execute(text("DELETE FROM audit_log"))


async def test_audit_log_truncate_is_rejected_by_trigger(clean_db: AsyncEngine) -> None:
    with pytest.raises(DBAPIError, match="audit_log is append-only: TRUNCATE is not allowed"):
        async with clean_db.begin() as connection:
            await connection.execute(text("TRUNCATE audit_log CASCADE"))


async def test_truncate_all_bypasses_the_guard_only_for_itself(
    uow_factory: SqlAlchemyUnitOfWorkFactory, clean_db: AsyncEngine
) -> None:
    async with uow_factory() as uow:
        await _append(uow)
        await uow.commit()

    async with clean_db.begin() as connection:
        await truncate_all(connection)

    async with clean_db.connect() as connection:
        remaining = await connection.scalar(text("SELECT count(*) FROM audit_log"))
        enabled = await connection.scalars(
            text(
                "SELECT tgenabled::text FROM pg_trigger"
                " WHERE tgrelid = 'audit_log'::regclass AND NOT tgisinternal"
            )
        )
        assert remaining == 0
        assert set(enabled) == {"O"}, "every guard trigger is enabled again"
    async with uow_factory() as uow:
        assert (await _append(uow)).id == 1, "identities restart"


async def test_signatures_link_to_their_audit_entry(
    uow_factory: SqlAlchemyUnitOfWorkFactory, batch: Batch, user: User
) -> None:
    async with uow_factory() as uow:
        review_entry = await _append(uow, entity_type="batch", entity_id=str(batch.id))
        release_entry = await _append(uow, entity_type="batch", entity_id=str(batch.id))
        released = await uow.signatures.add(
            user_id=user.id,
            batch_id=batch.id,
            meaning=SignatureMeaning.RELEASED,
            reason="All checks passed, release approved",
            signed_at=TS + timedelta(hours=1),
            audit_log_id=release_entry.id,
        )
        reviewed = await uow.signatures.add(
            user_id=user.id,
            batch_id=batch.id,
            meaning=SignatureMeaning.REVIEWED,
            reason="Batch record reviewed",
            signed_at=TS,
            audit_log_id=review_entry.id,
        )
        with pytest.raises(ConflictError):
            await uow.signatures.add(
                user_id=user.id,
                batch_id=batch.id,
                meaning=SignatureMeaning.REJECTED,
                reason="Second signature on the same entry",
                signed_at=TS,
                audit_log_id=release_entry.id,
            )
        await uow.commit()

    async with uow_factory() as uow:
        assert await uow.signatures.list_for_batch(batch.id) == [reviewed, released]
        assert await uow.signatures.list_for_batch(batch.id + 1) == []
    assert released.meaning is SignatureMeaning.RELEASED
    assert released.signed_at == TS + timedelta(hours=1)
