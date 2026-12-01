"""Read model of the live dashboard's first render.

After the first render the page is kept current by the WebSocket feed; this
view only has to be right at the moment the page loads.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from pressline.config import SpcSettings
from pressline.domain.models import Alarm, AlarmState, Batch, Machine, Product, SubgroupStats
from pressline.ports.repositories import UnitOfWorkFactory
from pressline.services._common import found
from pressline.services.spc_metrics import batch_statistics

DEFAULT_SERIES_POINTS = 120
DEFAULT_OPEN_ALARMS = 20


@dataclass(frozen=True, slots=True)
class DashboardKpis:
    """KPI tiles. Batch figures are ``None``/0 while no batch is running or data is missing."""

    tablet_count: int
    mean_weight_mg: float | None
    cpk: float | None
    open_alarm_count: int


@dataclass(frozen=True, slots=True)
class DashboardView:
    """Machine, running batch and its product, KPIs, open alarms and recent chart data.

    ``open_alarms`` (newest first, at most ``DEFAULT_OPEN_ALARMS``) and
    ``kpis.open_alarm_count`` cover the whole machine, not only the running
    batch. ``mean_weight_series`` holds the newest subgroups of the running
    batch in chronological order; ``last_revolution_forces`` maps station to
    main force (kN) of the newest revolution of that batch.
    """

    machine: Machine
    batch: Batch | None
    product: Product | None
    kpis: DashboardKpis
    open_alarms: tuple[Alarm, ...]
    mean_weight_series: tuple[SubgroupStats, ...]
    last_revolution_forces: Mapping[int, float]


class DashboardService:
    """Builds the dashboard read model for one machine."""

    def __init__(self, uow_factory: UnitOfWorkFactory, spc_settings: SpcSettings) -> None:
        self._uow_factory = uow_factory
        self._spc = spc_settings

    async def view(
        self,
        machine_code: str,
        *,
        series_points: int = DEFAULT_SERIES_POINTS,
        open_alarm_limit: int = DEFAULT_OPEN_ALARMS,
    ) -> DashboardView:
        """Return the dashboard of ``machine_code`` or raise ``NotFoundError``."""
        async with self._uow_factory() as uow:
            machine = found(await uow.machines.get_by_code(machine_code), f"machine {machine_code}")
            batch = await uow.batches.get_running_for_machine(machine.id)
            open_alarms = await uow.alarms.list(
                state=AlarmState.OPEN, machine_id=machine.id, limit=open_alarm_limit
            )
            open_count = await uow.alarms.count_open(machine_id=machine.id)
            if batch is None:
                return DashboardView(
                    machine=machine,
                    batch=None,
                    product=None,
                    kpis=DashboardKpis(0, None, None, open_count),
                    open_alarms=tuple(open_alarms),
                    mean_weight_series=(),
                    last_revolution_forces={},
                )
            product = found(await uow.products.get(batch.product_id), "product")
            stats = await batch_statistics(
                uow, batch.id, product, baseline_subgroups=self._spc.baseline_subgroups
            )
            series = await uow.measurements.subgroups(batch.id, last=series_points)
            forces = await uow.measurements.station_force_means(
                machine_id=machine.id, batch_id=batch.id, last_revolutions=1
            )
        summary = stats.weight_summary
        return DashboardView(
            machine=machine,
            batch=batch,
            product=product,
            kpis=DashboardKpis(
                tablet_count=summary.count if summary else 0,
                mean_weight_mg=summary.mean if summary else None,
                cpk=stats.capability.cpk if stats.capability else None,
                open_alarm_count=open_count,
            ),
            open_alarms=tuple(open_alarms),
            mean_weight_series=tuple(series),
            last_revolution_forces=dict(sorted(forces.items())),
        )
