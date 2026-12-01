"""Read models of a batch: the detail page, the SPC view and the measurement pages.

These are query-only use cases (no role check, nothing audited): any logged-in
user may read them; the web layer enforces "logged in".
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Final

from pressline.config import SpcSettings
from pressline.domain.errors import ValidationError
from pressline.domain.models import (
    Alarm,
    Batch,
    Machine,
    MeasurementRow,
    Product,
    Signature,
    SubgroupStats,
    User,
    ValueSummary,
)
from pressline.domain.spc import Capability, ControlLimits
from pressline.ports.repositories import UnitOfWork, UnitOfWorkFactory
from pressline.services._common import found
from pressline.services.spc_metrics import BaselineStatus, batch_statistics

MAX_MEASUREMENT_PAGE_SIZE: Final = 1000

MeasurementKey = tuple[datetime, int, int]
"""Keyset position of a measurement: ``(ts, revolution_id, station)``."""


@dataclass(frozen=True, slots=True)
class SignatureView:
    """A signature with the signer's names, as shown on the batch detail page."""

    signature: Signature
    signer_username: str
    signer_full_name: str


@dataclass(frozen=True, slots=True)
class BatchDetail:
    """Everything the batch detail page shows besides the charts.

    ``alarms`` are newest first and include acknowledged ones (batch history);
    ``signatures`` are in chronological order. ``acknowledged_by_names`` maps
    the user id of every alarm acknowledgement to that user's full name.
    """

    batch: Batch
    product: Product
    machine: Machine
    created_by: User
    started_by: User | None
    signatures: tuple[SignatureView, ...]
    alarms: tuple[Alarm, ...]
    open_high_alarm_count: int
    acknowledged_by_names: Mapping[int, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SpcView:
    """Control chart, capability and heatmap data of one batch.

    ``limits`` is ``None`` until the baseline is complete, ``capability``
    whenever it cannot be computed (no limits, no spread). ``subgroups`` are
    the newest ``chart_points`` subgroups in chronological order.
    ``station_force_means`` maps station number to mean main force (kN) over
    the batch's stored measurements (empty once retention dropped them).
    """

    batch_id: int
    product: Product
    baseline: BaselineStatus
    limits: ControlLimits | None
    subgroups: tuple[SubgroupStats, ...]
    capability: Capability | None
    weight_summary: ValueSummary | None
    station_force_means: Mapping[int, float]
    revolution_count: int
    tablet_count: int


@dataclass(frozen=True, slots=True)
class MeasurementPage:
    """One page of measurements ordered by ``(ts, revolution_id, station)``.

    ``next_after`` is the key of the last row when another page exists; pass
    it as ``after`` to get that page. ``None`` means this is the last page.
    """

    rows: tuple[MeasurementRow, ...]
    next_after: MeasurementKey | None


class BatchViewService:
    """Builds the batch detail and SPC read models."""

    def __init__(self, uow_factory: UnitOfWorkFactory, spc_settings: SpcSettings) -> None:
        self._uow_factory = uow_factory
        self._spc = spc_settings

    async def detail(self, batch_id: int) -> BatchDetail:
        """Return the batch with product, machine, people, signatures and alarms."""
        async with self._uow_factory() as uow:
            batch = found(await uow.batches.get(batch_id), f"batch {batch_id}")
            signatures = await uow.signatures.list_for_batch(batch.id)
            alarms = tuple(await uow.alarms.list(batch_id=batch.id, limit=500))
            return BatchDetail(
                batch=batch,
                product=found(await uow.products.get(batch.product_id), "product"),
                machine=found(await uow.machines.get(batch.machine_id), "machine"),
                created_by=found(await uow.users.get(batch.created_by), "creator"),
                started_by=(
                    await uow.users.get(batch.started_by) if batch.started_by is not None else None
                ),
                signatures=tuple([await _signature_view(uow, s) for s in signatures]),
                alarms=alarms,
                open_high_alarm_count=await uow.alarms.count_open_high(batch.id),
                acknowledged_by_names=await _acknowledger_names(uow, alarms),
            )

    async def spc_view(self, batch_id: int) -> SpcView:
        """Return control limits, subgroup series, capability and per-station force means."""
        async with self._uow_factory() as uow:
            batch = found(await uow.batches.get(batch_id), f"batch {batch_id}")
            product = found(await uow.products.get(batch.product_id), "product")
            stats = await batch_statistics(
                uow, batch.id, product, baseline_subgroups=self._spc.baseline_subgroups
            )
            subgroups = await uow.measurements.subgroups(batch.id, last=self._spc.chart_points)
            station_means = await uow.measurements.station_force_means(
                machine_id=batch.machine_id, batch_id=batch.id, last_revolutions=None
            )
            revolution_count = await uow.measurements.count_revolutions(batch.id)
        return SpcView(
            batch_id=batch.id,
            product=product,
            baseline=stats.baseline,
            limits=stats.limits,
            subgroups=tuple(subgroups),
            capability=stats.capability,
            weight_summary=stats.weight_summary,
            station_force_means=dict(sorted(station_means.items())),
            revolution_count=revolution_count,
            tablet_count=stats.weight_summary.count if stats.weight_summary else 0,
        )

    async def measurements(
        self,
        batch_id: int,
        *,
        ts_from: datetime | None = None,
        ts_to: datetime | None = None,
        station: int | None = None,
        after: MeasurementKey | None = None,
        limit: int = 500,
    ) -> MeasurementPage:
        """Return a page of the batch's tablet measurements (keyset paging).

        ``ts_from`` is inclusive, ``ts_to`` exclusive; ``limit`` is clamped to
        ``1..MAX_MEASUREMENT_PAGE_SIZE``. Raises ``NotFoundError`` for an
        unknown batch and ``ValidationError`` for an empty time window.
        """
        if ts_from is not None and ts_to is not None and ts_from >= ts_to:
            raise ValidationError("'from' must be earlier than 'to'")
        page_size = max(1, min(limit, MAX_MEASUREMENT_PAGE_SIZE))
        async with self._uow_factory() as uow:
            batch = found(await uow.batches.get(batch_id), f"batch {batch_id}")
            # One extra row tells whether another page exists.
            rows = await uow.measurements.list_measurements(
                batch.id,
                ts_from=ts_from,
                ts_to=ts_to,
                station=station,
                after=after,
                limit=page_size + 1,
            )
        page = tuple(rows[:page_size])
        if len(rows) <= page_size:
            return MeasurementPage(rows=page, next_after=None)
        last = page[-1]
        return MeasurementPage(rows=page, next_after=(last.ts, last.revolution_id, last.station))


async def _acknowledger_names(uow: UnitOfWork, alarms: Sequence[Alarm]) -> dict[int, str]:
    user_ids = {alarm.acknowledged_by for alarm in alarms if alarm.acknowledged_by is not None}
    names: dict[int, str] = {}
    for user_id in sorted(user_ids):
        user = await uow.users.get(user_id)
        if user is not None:
            names[user_id] = user.full_name
    return names


async def _signature_view(uow: UnitOfWork, signature: Signature) -> SignatureView:
    signer = found(await uow.users.get(signature.user_id), f"user {signature.user_id}")
    return SignatureView(
        signature=signature, signer_username=signer.username, signer_full_name=signer.full_name
    )
