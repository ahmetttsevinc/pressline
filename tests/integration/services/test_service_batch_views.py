"""BatchViewService: the batch detail and SPC read models."""

from __future__ import annotations

import pytest
from tests.integration.services.service_helpers import (
    BASELINE,
    CHART_POINTS,
    PASSWORDS,
    STATIONS,
    People,
    add_revolutions,
    raise_alarm,
)

from pressline.domain.errors import NotFoundError
from pressline.domain.models import AlarmState, Batch, Machine, SignatureMeaning
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory
from pressline.services import Services


async def test_detail_contains_people_signatures_and_alarm_history(
    services: Services,
    people: People,
    machine: Machine,
    completed_batch: Batch,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
) -> None:
    alarm_id = await raise_alarm(uow_factory, machine, completed_batch)
    await services.alarms.acknowledge(people.qa, alarm_id, "Re-weighed, within limits.")
    await services.signatures.sign_batch(
        session_user=people.qa,
        username="qa",
        password=PASSWORDS["qa"],
        batch_id=completed_batch.id,
        meaning=SignatureMeaning.RELEASED,
        reason="Reviewed and within specification.",
    )

    detail = await services.batch_views.detail(completed_batch.id)

    assert detail.product.code == "PARA-500"
    assert detail.machine.code == "PRESS01"
    assert detail.created_by == detail.started_by == people.operator
    [signature] = detail.signatures
    assert signature.signer_full_name == "Qa Person"
    assert signature.signature.meaning is SignatureMeaning.RELEASED
    [alarm] = detail.alarms
    assert alarm.state is AlarmState.ACKNOWLEDGED
    assert detail.open_high_alarm_count == 0


async def test_spc_view_of_a_batch_without_data(services: Services, planned_batch: Batch) -> None:
    view = await services.batch_views.spc_view(planned_batch.id)

    assert view.baseline.available == 0
    assert not view.baseline.complete
    assert view.limits is None
    assert view.capability is None
    assert view.weight_summary is None
    assert view.subgroups == ()
    assert view.station_force_means == {}
    assert view.tablet_count == 0


async def test_spc_view_before_the_baseline_is_complete(
    services: Services,
    machine: Machine,
    running_batch: Batch,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
) -> None:
    await add_revolutions(uow_factory, machine, running_batch, BASELINE - 1)

    view = await services.batch_views.spc_view(running_batch.id)

    assert view.baseline.available == BASELINE - 1
    assert view.limits is None
    assert view.capability is None
    assert len(view.subgroups) == BASELINE - 1
    assert view.tablet_count == (BASELINE - 1) * STATIONS


async def test_spc_view_with_complete_baseline(
    services: Services,
    machine: Machine,
    running_batch: Batch,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
) -> None:
    revolutions = CHART_POINTS + 5
    await add_revolutions(uow_factory, machine, running_batch, revolutions)

    view = await services.batch_views.spc_view(running_batch.id)

    assert view.baseline.complete
    assert view.limits is not None
    assert view.limits.subgroup_count == BASELINE
    assert view.limits.lcl_x < view.limits.center < view.limits.ucl_x
    assert view.capability is not None
    assert view.capability.cpk <= view.capability.cp
    # Only the newest chart_points subgroups, oldest first.
    assert [s.revolution_id for s in view.subgroups] == list(range(6, revolutions + 1))
    assert sorted(view.station_force_means) == list(range(1, STATIONS + 1))
    assert view.station_force_means[10] == pytest.approx(20.1)
    assert view.revolution_count == revolutions
    assert view.tablet_count == revolutions * STATIONS


async def test_spc_view_degrades_gracefully_without_variance(
    services: Services,
    machine: Machine,
    running_batch: Batch,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
) -> None:
    await add_revolutions(
        uow_factory, machine, running_batch, BASELINE + 2, weight=lambda _i, _s: 500.0
    )

    view = await services.batch_views.spc_view(running_batch.id)

    assert view.baseline.complete
    assert view.limits is None
    assert view.capability is None
    assert view.weight_summary is not None
    assert view.weight_summary.mean == pytest.approx(500.0)


async def test_unknown_batch_is_not_found(services: Services) -> None:
    with pytest.raises(NotFoundError):
        await services.batch_views.detail(404)
    with pytest.raises(NotFoundError):
        await services.batch_views.spc_view(404)
