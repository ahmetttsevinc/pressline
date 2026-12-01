"""Read models of a batch: the detail page and the SPC view.

These are query-only use cases (no role check, nothing audited): any logged-in
user may read them; the web layer enforces "logged in".
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from pressline.config import SpcSettings
from pressline.domain.models import (
    Alarm,
    Batch,
    Machine,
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
    ``signatures`` are in chronological order.
    """

    batch: Batch
    product: Product
    machine: Machine
    created_by: User
    started_by: User | None
    signatures: tuple[SignatureView, ...]
    alarms: tuple[Alarm, ...]
    open_high_alarm_count: int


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
            return BatchDetail(
                batch=batch,
                product=found(await uow.products.get(batch.product_id), "product"),
                machine=found(await uow.machines.get(batch.machine_id), "machine"),
                created_by=found(await uow.users.get(batch.created_by), "creator"),
                started_by=(
                    await uow.users.get(batch.started_by) if batch.started_by is not None else None
                ),
                signatures=tuple([await _signature_view(uow, s) for s in signatures]),
                alarms=tuple(await uow.alarms.list(batch_id=batch.id, limit=500)),
                open_high_alarm_count=await uow.alarms.count_open_high(batch.id),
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


async def _signature_view(uow: UnitOfWork, signature: Signature) -> SignatureView:
    signer = found(await uow.users.get(signature.user_id), f"user {signature.user_id}")
    return SignatureView(
        signature=signature, signer_username=signer.username, signer_full_name=signer.full_name
    )
