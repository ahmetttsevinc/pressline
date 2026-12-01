"""Reference data and record builders for the repository tests."""

from __future__ import annotations

import statistics
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest

from pressline.domain.models import (
    Batch,
    Machine,
    Product,
    ProductFields,
    RevolutionRecord,
    Role,
    SourceKind,
    SubgroupStats,
    TabletMeasurement,
    User,
)
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory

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


@dataclass(frozen=True, slots=True)
class Revolution:
    """Arguments for ``MeasurementRepository.add_revolution`` minus machine and batch."""

    record: RevolutionRecord
    weight_stats: SubgroupStats
    main_force_mean_kn: float


RevolutionBuilder = Callable[..., Revolution]


def build_revolution(
    revolution_id: int,
    *,
    ts: datetime | None = None,
    stations: int = STATIONS,
    weight: Callable[[int], float] = lambda station: 495.0 + station * 0.25,
    main_force: Callable[[int], float] = lambda station: 20.0 + station * 0.01,
) -> Revolution:
    """A revolution with deterministic values; ``weight``/``main_force`` map station -> value."""
    when = ts or T0 + timedelta(seconds=2 * revolution_id)
    tablets = tuple(
        TabletMeasurement(
            station=station,
            pre_force_kn=3.0,
            main_force_kn=main_force(station),
            ejection_force_n=350.0,
            weight_mg=weight(station),
        )
        for station in range(1, stations + 1)
    )
    weights = [tablet.weight_mg for tablet in tablets]
    return Revolution(
        record=RevolutionRecord(
            machine_code="PRESS01",
            revolution_id=revolution_id,
            ts=when,
            turret_speed_rpm=30.0,
            source=SourceKind.OPCUA,
            measurements=tablets,
        ),
        weight_stats=SubgroupStats(
            revolution_id=revolution_id,
            ts=when,
            n=len(weights),
            mean=statistics.fmean(weights),
            std=statistics.stdev(weights),
        ),
        main_force_mean_kn=statistics.fmean(tablet.main_force_kn for tablet in tablets),
    )


@pytest.fixture
def product_fields() -> ProductFields:
    """The fields of the ``product`` fixture."""
    return PRODUCT_FIELDS


@pytest.fixture
def make_revolution() -> RevolutionBuilder:
    """Return ``build_revolution``."""
    return build_revolution


@pytest.fixture
async def user(uow_factory: SqlAlchemyUnitOfWorkFactory) -> User:
    """A committed operator."""
    async with uow_factory() as uow:
        created = await uow.users.add(
            username="olivia", full_name="Olivia Operator", password_hash="hash", role=Role.OPERATOR
        )
        await uow.commit()
    return created


@pytest.fixture
async def machine(uow_factory: SqlAlchemyUnitOfWorkFactory) -> Machine:
    """A committed 36-station press."""
    async with uow_factory() as uow:
        created = await uow.machines.add(code="PRESS01", name="Press 1", station_count=STATIONS)
        await uow.commit()
    return created


@pytest.fixture
async def product(uow_factory: SqlAlchemyUnitOfWorkFactory) -> Product:
    """A committed product."""
    async with uow_factory() as uow:
        created = await uow.products.add(PRODUCT_FIELDS)
        await uow.commit()
    return created


@pytest.fixture
async def batch(
    uow_factory: SqlAlchemyUnitOfWorkFactory, user: User, machine: Machine, product: Product
) -> Batch:
    """A committed PLANNED batch of ``product`` on ``machine``."""
    async with uow_factory() as uow:
        created = await uow.batches.add(
            batch_number="B-0001",
            product_id=product.id,
            machine_id=machine.id,
            planned_quantity=100_000,
            created_by=user.id,
        )
        await uow.commit()
    return created
