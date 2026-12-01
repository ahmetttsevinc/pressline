"""Constants and helpers shared by the service tests (fixtures are in ``conftest.py``)."""

from __future__ import annotations

import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from pressline.domain import spc
from pressline.domain.models import (
    AlarmCandidate,
    AlarmCode,
    AuditEntry,
    Batch,
    Machine,
    ProductFields,
    RevolutionRecord,
    Severity,
    SourceKind,
    TabletMeasurement,
    User,
)
from pressline.ports.repositories import UnitOfWorkFactory

T0 = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)
STATIONS = 36
BASELINE = 5
CHART_POINTS = 10
PASSWORDS = {
    "admin": "admin-pass-1",
    "operator": "operator-pass-1",
    "qa": "qa-pass-1",
    "qa2": "qa2-pass-1",
}
PARA_500 = ProductFields(
    code="PARA-500",
    name="Paracetamol 500 mg",
    target_weight_mg=500.0,
    weight_lsl_mg=475.0,
    weight_usl_mg=525.0,
    main_force_min_kn=10.0,
    main_force_max_kn=30.0,
    ejection_force_max_n=600.0,
)


@dataclass(frozen=True, slots=True)
class People:
    """One committed, active user per role (plus a second QA)."""

    admin: User
    operator: User
    qa: User
    qa2: User


WeightFn = Callable[[int, int], float]
"""``(revolution_index, station) -> weight_mg``."""


def nominal_weight(index: int, station: int) -> float:
    """Deterministic weights around 500 mg with spread inside and between revolutions."""
    return 500.0 + ((station * 7 + index * 3) % 11 - 5) * 0.4


async def add_revolutions(
    uow_factory: UnitOfWorkFactory,
    machine: Machine,
    batch: Batch,
    count: int,
    *,
    weight: WeightFn = nominal_weight,
    first_id: int = 1,
) -> None:
    """Store ``count`` revolutions of the batch, as the ingest pipeline would."""
    async with uow_factory() as uow:
        for index in range(count):
            revolution_id = first_id + index
            ts = T0 + timedelta(seconds=2 * revolution_id)
            tablets = tuple(
                TabletMeasurement(
                    station=station,
                    pre_force_kn=3.0,
                    main_force_kn=20.0 + station * 0.01,
                    ejection_force_n=350.0,
                    weight_mg=weight(index, station),
                )
                for station in range(1, machine.station_count + 1)
            )
            weights = [tablet.weight_mg for tablet in tablets]
            await uow.measurements.add_revolution(
                machine_id=machine.id,
                batch_id=batch.id,
                record=RevolutionRecord(
                    machine_code=machine.code,
                    revolution_id=revolution_id,
                    ts=ts,
                    turret_speed_rpm=30.0,
                    source=SourceKind.OPCUA,
                    measurements=tablets,
                ),
                weight_stats=spc.subgroup_stats(revolution_id, ts, weights),
                main_force_mean_kn=statistics.fmean(t.main_force_kn for t in tablets),
            )
        await uow.commit()


async def raise_alarm(
    uow_factory: UnitOfWorkFactory,
    machine: Machine,
    batch: Batch | None,
    *,
    code: AlarmCode = AlarmCode.WEIGHT_OUT_OF_SPEC,
    severity: Severity = Severity.HIGH,
    station: int | None = 7,
) -> int:
    """Persist an OPEN alarm (as the ingest pipeline would) and return its id."""
    async with uow_factory() as uow:
        alarm = await uow.alarms.add(
            machine_id=machine.id,
            batch_id=batch.id if batch else None,
            candidate=AlarmCandidate(
                code=code, severity=severity, message=f"{code.value} test", station=station
            ),
            raised_at=T0,
        )
        await uow.commit()
    return alarm.id


async def audit_entries(uow_factory: UnitOfWorkFactory) -> Sequence[AuditEntry]:
    """All audit entries in chain order."""
    async with uow_factory() as uow:
        return await uow.audit.list_ascending()


async def actions(uow_factory: UnitOfWorkFactory) -> list[str]:
    """The ``action`` of every audit entry in chain order."""
    return [entry.action for entry in await audit_entries(uow_factory)]
