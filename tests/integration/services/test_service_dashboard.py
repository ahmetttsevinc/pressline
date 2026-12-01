"""DashboardService: the first render of the live dashboard."""

from __future__ import annotations

import pytest
from tests.integration.services.service_helpers import (
    BASELINE,
    STATIONS,
    add_revolutions,
    raise_alarm,
)

from pressline.domain.errors import NotFoundError
from pressline.domain.models import Batch, Machine
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory
from pressline.services import Services


async def test_dashboard_without_running_batch(
    services: Services, machine: Machine, uow_factory: SqlAlchemyUnitOfWorkFactory
) -> None:
    await raise_alarm(uow_factory, machine, None)

    view = await services.dashboard.view("PRESS01")

    assert view.machine == machine
    assert view.batch is None
    assert view.product is None
    assert view.kpis.tablet_count == 0
    assert view.kpis.mean_weight_mg is None
    assert view.kpis.cpk is None
    assert view.kpis.open_alarm_count == 1
    assert len(view.open_alarms) == 1
    assert view.mean_weight_series == ()
    assert view.last_revolution_forces == {}


async def test_dashboard_with_running_batch(
    services: Services,
    machine: Machine,
    running_batch: Batch,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
) -> None:
    await add_revolutions(uow_factory, machine, running_batch, BASELINE + 3)
    for _ in range(3):
        await raise_alarm(uow_factory, machine, running_batch)

    view = await services.dashboard.view("PRESS01", series_points=4, open_alarm_limit=2)

    assert view.batch == running_batch
    assert view.product is not None
    assert view.product.code == "PARA-500"
    assert view.kpis.tablet_count == (BASELINE + 3) * STATIONS
    assert view.kpis.mean_weight_mg == pytest.approx(500.0, abs=1.0)
    assert view.kpis.cpk is not None
    assert view.kpis.cpk > 1.33
    assert view.kpis.open_alarm_count == 3
    assert len(view.open_alarms) == 2
    assert [s.revolution_id for s in view.mean_weight_series] == [5, 6, 7, 8]
    assert len(view.last_revolution_forces) == STATIONS


async def test_unknown_machine_is_not_found(services: Services) -> None:
    with pytest.raises(NotFoundError):
        await services.dashboard.view("PRESS99")
