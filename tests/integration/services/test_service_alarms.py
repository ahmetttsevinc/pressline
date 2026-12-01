"""AlarmService: listing and the audited acknowledgement with a mandatory comment."""

from __future__ import annotations

import pytest
from tests.integration.services.service_helpers import (
    T0,
    People,
    actions,
    audit_entries,
    raise_alarm,
)

from pressline.audit.service import AuditAction
from pressline.domain.errors import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from pressline.domain.models import AlarmCode, AlarmState, Batch, Machine, Severity
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory
from pressline.services import Services


@pytest.mark.parametrize("actor", ["operator", "qa"])
async def test_acknowledge_records_who_when_and_why(
    services: Services,
    people: People,
    machine: Machine,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    actor: str,
) -> None:
    alarm_id = await raise_alarm(uow_factory, machine, None)
    user = getattr(people, actor)

    alarm = await services.alarms.acknowledge(user, alarm_id, "  Punch 7 inspected.  ")

    assert alarm.state is AlarmState.ACKNOWLEDGED
    assert alarm.acknowledged_by == user.id
    assert alarm.acknowledged_at == T0
    assert alarm.ack_comment == "Punch 7 inspected."
    [entry] = await audit_entries(uow_factory)
    assert entry.action == AuditAction.ALARM_ACKNOWLEDGED
    assert entry.entity_id == str(alarm_id)
    assert entry.payload["comment"] == "Punch 7 inspected."
    assert entry.payload["code"] == "WEIGHT_OUT_OF_SPEC"


@pytest.mark.parametrize("comment", ["", "   ", "ok"])
async def test_comment_is_mandatory(
    services: Services,
    people: People,
    machine: Machine,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    comment: str,
) -> None:
    alarm_id = await raise_alarm(uow_factory, machine, None)
    with pytest.raises(ValidationError, match="comment"):
        await services.alarms.acknowledge(people.operator, alarm_id, comment)
    assert (await services.alarms.get(alarm_id)).state is AlarmState.OPEN


async def test_admin_cannot_acknowledge(
    services: Services, people: People, machine: Machine, uow_factory: SqlAlchemyUnitOfWorkFactory
) -> None:
    alarm_id = await raise_alarm(uow_factory, machine, None)
    with pytest.raises(PermissionDeniedError):
        await services.alarms.acknowledge(people.admin, alarm_id, "Looks fine to me.")
    assert await actions(uow_factory) == []


async def test_acknowledging_twice_or_unknown_alarm_fails(
    services: Services, people: People, machine: Machine, uow_factory: SqlAlchemyUnitOfWorkFactory
) -> None:
    alarm_id = await raise_alarm(uow_factory, machine, None)
    await services.alarms.acknowledge(people.operator, alarm_id, "First look.")

    with pytest.raises(ConflictError):
        await services.alarms.acknowledge(people.qa, alarm_id, "Second look.")
    with pytest.raises(NotFoundError):
        await services.alarms.acknowledge(people.qa, alarm_id + 1, "Nothing here.")
    assert await actions(uow_factory) == [AuditAction.ALARM_ACKNOWLEDGED]


async def test_list_filters(
    services: Services,
    people: People,
    machine: Machine,
    running_batch: Batch,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
) -> None:
    on_batch = await raise_alarm(uow_factory, machine, running_batch)
    loose = await raise_alarm(
        uow_factory, machine, None, code=AlarmCode.DATA_GAP, severity=Severity.LOW, station=None
    )
    await services.alarms.acknowledge(people.operator, loose, "Network blip.")

    assert [a.id for a in await services.alarms.list(batch_id=running_batch.id)] == [on_batch]
    assert [a.id for a in await services.alarms.list(state=AlarmState.OPEN)] == [on_batch]
    assert {a.id for a in await services.alarms.list(machine_id=machine.id)} == {on_batch, loose}
