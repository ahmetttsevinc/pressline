"""The demo seed against PostgreSQL: content, idempotency, ``--reset`` and the audit chain."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from pressline import seed as seed_module
from pressline.audit.service import AuditAction, AuditService
from pressline.auth.passwords import FAST_INSECURE_PARAMETERS, PasswordHasher
from pressline.config import DatabaseSettings, Settings
from pressline.domain.models import AlarmCode, AlarmState, BatchState, SignatureMeaning
from pressline.persistence.db import create_session_factory
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory
from pressline.ports.clock import FixedClock
from pressline.services import build_services

NOW = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)
HISTORY_NUMBER = "PARA-500-20261130-01"
RUNNING_NUMBER = "PARA-500-20261201-01"
HASHER = PasswordHasher(FAST_INSECURE_PARAMETERS)


@pytest.fixture
def settings(database_settings: DatabaseSettings) -> Settings:
    return Settings(database=database_settings)


@pytest.fixture
def uow_factory(clean_db: AsyncEngine) -> SqlAlchemyUnitOfWorkFactory:
    return SqlAlchemyUnitOfWorkFactory(create_session_factory(clean_db))


async def _seed(
    engine: AsyncEngine, settings: Settings, *, reset: bool = False, now: datetime = NOW
) -> seed_module.SeedReport:
    return await seed_module.seed(
        engine, settings, reset=reset, clock=FixedClock(now), hasher=HASHER
    )


async def _audit_actions(uow_factory: SqlAlchemyUnitOfWorkFactory) -> list[str]:
    async with uow_factory() as uow:
        return [entry.action for entry in await uow.audit.list_ascending(limit=10_000)]


async def test_seed_creates_the_documented_demo_data(
    clean_db: AsyncEngine, settings: Settings, uow_factory: SqlAlchemyUnitOfWorkFactory
) -> None:
    report = await _seed(clean_db, settings)

    assert report.users == ["admin", "operator", "qa", "qa2"]
    assert report.machines == ["PRESS01"]
    assert report.products == ["PARA-500", "IBU-400"]
    assert report.batches == [HISTORY_NUMBER, RUNNING_NUMBER]
    async with uow_factory() as uow:
        machine = await uow.machines.get_by_code("PRESS01")
        history = await uow.batches.get_by_number(HISTORY_NUMBER)
        running = await uow.batches.get_by_number(RUNNING_NUMBER)
        operator = await uow.users.get_by_username("operator")
        qa = await uow.users.get_by_username("qa")
        assert machine is not None
        assert history is not None
        assert running is not None
        assert operator is not None
        assert qa is not None
        revolutions = await uow.measurements.count_revolutions(history.id)
        signatures = await uow.signatures.list_for_batch(history.id)
        alarms = await uow.alarms.list(batch_id=history.id)
        ibu = await uow.products.get_by_code("IBU-400")

    assert machine.station_count == 36
    assert machine.last_revolution_id is None
    assert ibu is not None
    assert ibu.weight_lsl_mg < ibu.target_weight_mg < ibu.weight_usl_mg
    assert history.state is BatchState.RELEASED
    assert history.created_by == history.started_by == operator.id
    assert history.completed_at is not None
    assert history.completed_at == NOW - timedelta(days=1)
    assert history.created_at < history.started_at < history.completed_at  # type: ignore[operator]
    assert revolutions == seed_module.HISTORY_REVOLUTIONS
    [signature] = signatures
    assert signature.user_id == qa.id
    assert signature.meaning is SignatureMeaning.RELEASED
    assert signature.signed_at < NOW
    [gap] = alarms
    assert gap.code is AlarmCode.DATA_GAP
    assert gap.state is AlarmState.ACKNOWLEDGED
    assert gap.acknowledged_by == operator.id
    assert running.state is BatchState.RUNNING
    assert running.machine_id == machine.id
    assert running.started_by == operator.id


async def test_seeded_audit_chain_is_genuine_and_verifies(
    clean_db: AsyncEngine, settings: Settings, uow_factory: SqlAlchemyUnitOfWorkFactory
) -> None:
    await _seed(clean_db, settings)

    actions = await _audit_actions(uow_factory)
    result = await AuditService(FixedClock(NOW)).verify(uow_factory)

    assert result.ok
    assert result.checked == len(actions)
    assert actions[:4] == [AuditAction.USER_CREATED] * 4
    assert actions[4:7] == [
        AuditAction.MACHINE_CREATED,
        AuditAction.PRODUCT_CREATED,
        AuditAction.PRODUCT_CREATED,
    ]
    assert actions[7:] == [
        AuditAction.BATCH_CREATED,
        AuditAction.BATCH_STARTED,
        AuditAction.ALARM_ACKNOWLEDGED,
        AuditAction.BATCH_COMPLETED,
        AuditAction.BATCH_SIGNED,
        AuditAction.BATCH_CREATED,
        AuditAction.BATCH_STARTED,
    ]
    async with uow_factory() as uow:
        signed = [e for e in await uow.audit.list(limit=100) if e.action == "BATCH_SIGNED"]
        history = await uow.batches.get_by_number(HISTORY_NUMBER)
        assert history is not None
        [signature] = await uow.signatures.list_for_batch(history.id)
    assert signature.audit_log_id == signed[0].id


async def test_seed_twice_changes_nothing(
    clean_db: AsyncEngine, settings: Settings, uow_factory: SqlAlchemyUnitOfWorkFactory
) -> None:
    await _seed(clean_db, settings)
    actions_before = await _audit_actions(uow_factory)

    report = await _seed(clean_db, settings, now=NOW + timedelta(days=1))

    assert report == seed_module.SeedReport()
    assert await _audit_actions(uow_factory) == actions_before
    async with uow_factory() as uow:
        assert len(await uow.users.list()) == 4
        assert len(await uow.products.list()) == 2
        assert len(await uow.batches.list()) == 2


async def test_seed_reset_starts_a_new_chain_with_system_reset(
    clean_db: AsyncEngine, settings: Settings, uow_factory: SqlAlchemyUnitOfWorkFactory
) -> None:
    await _seed(clean_db, settings)
    services = build_services(uow_factory, FixedClock(NOW), settings, HASHER)
    await services.auth.login("operator", "operator123!", "127.0.0.1")

    next_day = NOW + timedelta(days=1)
    report = await _seed(clean_db, settings, reset=True, now=next_day)

    assert report.reset
    assert report.batches == ["PARA-500-20261201-01", "PARA-500-20261202-01"]
    async with uow_factory() as uow:
        first = (await uow.audit.list_ascending(limit=1))[0]
        batches = await uow.batches.list()
    assert first.id == 1
    assert first.action == AuditAction.SYSTEM_RESET
    assert first.actor_label == "system:reset"
    assert AuditAction.LOGIN_SUCCESS not in await _audit_actions(uow_factory)
    assert sorted(b.state for b in batches) == [BatchState.RELEASED, BatchState.RUNNING]
    assert (await AuditService(FixedClock(next_day)).verify(uow_factory)).ok


async def test_production_admin_password_comes_from_settings(
    clean_db: AsyncEngine,
    database_settings: DatabaseSettings,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
) -> None:
    prod = Settings(env="prod", admin_password="a-long-prod-password", database=database_settings)
    await _seed(clean_db, prod)

    services = build_services(uow_factory, FixedClock(NOW), prod, HASHER)
    assert (await services.auth.login("admin", "a-long-prod-password", None)).username == "admin"
    assert (await services.auth.login("qa", "qa123456!", None)).username == "qa"


def test_production_seed_refuses_to_run_without_admin_password() -> None:
    with pytest.raises(ValueError, match="PRESSLINE_ADMIN_PASSWORD"):
        seed_module.admin_password(Settings(env="prod", admin_password=None))
    assert seed_module.admin_password(Settings(env="dev", admin_password=None)) == "admin123!"
