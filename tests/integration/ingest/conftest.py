"""Fixtures for pipeline and adapter tests against the real (TimescaleDB) database."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select

from pressline.config import IngestSettings, SpcSettings
from pressline.domain import batch as batch_rules
from pressline.domain.models import (
    Batch,
    Machine,
    Product,
    ProductFields,
    RevolutionRecord,
    Role,
    SourceKind,
    TabletMeasurement,
    User,
)
from pressline.ingest.pipeline import IngestPipeline
from pressline.persistence.tables import DbMeasurement, DbRevolution
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory
from pressline.ports.clock import FixedClock

T0 = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)
STATIONS = 36

PRODUCT_FIELDS = ProductFields(
    code="PARA500",
    name="Paracetamol 500 mg",
    target_weight_mg=500.0,
    weight_lsl_mg=475.0,
    weight_usl_mg=525.0,
    main_force_min_kn=10.0,
    main_force_max_kn=30.0,
    ejection_force_max_n=600.0,
)

RecordBuilder = Callable[..., RevolutionRecord]
PipelineBuilder = Callable[..., IngestPipeline]


def build_record(
    revolution_id: int,
    *,
    machine_code: str = "PRESS01",
    stations: int = STATIONS,
    source: SourceKind = SourceKind.OPCUA,
    weight: Callable[[int], float] = lambda station: 497.5 + (station % 6),
    main_force: Callable[[int], float] = lambda station: 20.0 + (station % 4) * 0.05,
    **overrides: Any,
) -> RevolutionRecord:
    """An in-spec revolution; ``weight`` / ``main_force`` map station number to value."""
    record = RevolutionRecord(
        machine_code=machine_code,
        revolution_id=revolution_id,
        ts=T0 + timedelta(seconds=2 * revolution_id),
        turret_speed_rpm=30.0,
        source=source,
        measurements=tuple(
            TabletMeasurement(
                station=station,
                pre_force_kn=3.0,
                main_force_kn=main_force(station),
                ejection_force_n=350.0,
                weight_mg=weight(station),
            )
            for station in range(1, stations + 1)
        ),
    )
    return replace(record, **overrides)


@pytest.fixture
def make_record() -> RecordBuilder:
    """Return ``build_record``."""
    return build_record


@pytest.fixture
def clock() -> FixedClock:
    """The pipeline's clock (alarm ``raised_at``, rejection ``received_at``)."""
    return FixedClock(T0 + timedelta(days=1))


@pytest.fixture
def make_pipeline(uow_factory: SqlAlchemyUnitOfWorkFactory, clock: FixedClock) -> PipelineBuilder:
    """Build a pipeline; keyword arguments override ``SpcSettings`` fields."""

    def build(**spc_overrides: Any) -> IngestPipeline:
        return IngestPipeline(uow_factory, SpcSettings(**spc_overrides), IngestSettings(), clock)

    return build


@pytest.fixture
def pipeline(make_pipeline: PipelineBuilder) -> IngestPipeline:
    """A pipeline with default SPC settings (baseline 25, window 10, threshold 5 %)."""
    return make_pipeline()


@pytest.fixture
async def operator(uow_factory: SqlAlchemyUnitOfWorkFactory) -> User:
    """A committed operator (may start batches)."""
    async with uow_factory() as uow:
        user = await uow.users.add(
            username="olivia", full_name="Olivia Operator", password_hash="hash", role=Role.OPERATOR
        )
        await uow.commit()
    return user


@pytest.fixture
async def machine(uow_factory: SqlAlchemyUnitOfWorkFactory) -> Machine:
    """A committed 36-station press ``PRESS01``."""
    async with uow_factory() as uow:
        created = await uow.machines.add(code="PRESS01", name="Press 1", station_count=STATIONS)
        await uow.commit()
    return created


@pytest.fixture
async def product(uow_factory: SqlAlchemyUnitOfWorkFactory) -> Product:
    """A committed product with the PARA-500 limits."""
    async with uow_factory() as uow:
        created = await uow.products.add(PRODUCT_FIELDS)
        await uow.commit()
    return created


BatchBuilder = Callable[..., Awaitable[Batch]]


@pytest.fixture
def make_batch(
    uow_factory: SqlAlchemyUnitOfWorkFactory, machine: Machine, product: Product, operator: User
) -> BatchBuilder:
    """Create a batch of ``product`` on ``machine`` (started if ``start=True``)."""

    async def build(number: str, *, start: bool, on_machine: Machine | None = None) -> Batch:
        async with uow_factory() as uow:
            batch = await uow.batches.add(
                batch_number=number,
                product_id=product.id,
                machine_id=(on_machine or machine).id,
                planned_quantity=100_000,
                created_by=operator.id,
            )
            if start:
                batch = await uow.batches.save(batch_rules.start(batch, operator, T0))
            await uow.commit()
        return batch

    return build


@pytest.fixture
async def running_batch(make_batch: BatchBuilder) -> Batch:
    """A RUNNING batch of ``product`` on ``machine``."""
    return await make_batch("B-RUN", start=True)


RowCounter = Callable[[], Awaitable[tuple[int, int]]]


@pytest.fixture
def row_counts(uow_factory: SqlAlchemyUnitOfWorkFactory) -> RowCounter:
    """Return an async function giving ``(revolutions, measurements)`` row counts."""

    async def count() -> tuple[int, int]:
        async with uow_factory() as uow:
            revolutions = await uow.session.scalar(select(func.count()).select_from(DbRevolution))
            measurements = await uow.session.scalar(select(func.count()).select_from(DbMeasurement))
        return revolutions or 0, measurements or 0

    return count
