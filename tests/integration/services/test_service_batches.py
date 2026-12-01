"""BatchService: create / start / complete with roles, conflicts and auditing."""

from __future__ import annotations

import pytest
from tests.integration.services.service_helpers import T0, People, actions, audit_entries

from pressline.audit.service import AuditAction
from pressline.domain.errors import (
    ConflictError,
    InvalidTransitionError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from pressline.domain.models import Batch, BatchState, Machine, Product
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory
from pressline.services import Services


async def _create(
    services: Services, people: People, machine: Machine, product: Product, number: str
) -> Batch:
    return await services.batches.create(
        people.admin,
        batch_number=number,
        product_id=product.id,
        machine_id=machine.id,
        planned_quantity=5_000,
    )


async def test_create_plans_batch_and_audits_it(
    planned_batch: Batch, people: People, uow_factory: SqlAlchemyUnitOfWorkFactory
) -> None:
    assert planned_batch.state is BatchState.PLANNED
    assert planned_batch.created_by == people.operator.id
    assert planned_batch.created_at == T0
    [entry] = await audit_entries(uow_factory)
    assert entry.action == AuditAction.BATCH_CREATED
    assert entry.payload == {
        "batch_number": "B-0001",
        "product_code": "PARA-500",
        "machine_code": "PRESS01",
        "planned_quantity": 10_000,
    }


async def test_full_lifecycle_is_audited(
    services: Services,
    people: People,
    completed_batch: Batch,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
) -> None:
    assert completed_batch.state is BatchState.COMPLETED
    assert completed_batch.started_by == people.operator.id
    assert await actions(uow_factory) == [
        AuditAction.BATCH_CREATED,
        AuditAction.BATCH_STARTED,
        AuditAction.BATCH_COMPLETED,
    ]
    completed = (await audit_entries(uow_factory))[-1]
    assert completed.payload["state_before"] == "RUNNING"
    assert completed.payload["state_after"] == "COMPLETED"


async def test_qa_cannot_create_and_admin_cannot_start(
    services: Services, people: People, machine: Machine, product: Product, planned_batch: Batch
) -> None:
    with pytest.raises(PermissionDeniedError):
        await services.batches.create(
            people.qa,
            batch_number="B-0002",
            product_id=product.id,
            machine_id=machine.id,
            planned_quantity=1,
        )
    with pytest.raises(PermissionDeniedError):
        await services.batches.start(people.admin, planned_batch.id)


@pytest.mark.usefixtures("running_batch")
async def test_second_running_batch_on_a_machine_is_a_conflict(
    services: Services,
    people: People,
    machine: Machine,
    product: Product,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
) -> None:
    second = await _create(services, people, machine, product, "B-0002")
    before = await actions(uow_factory)

    with pytest.raises(ConflictError):
        await services.batches.start(people.operator, second.id)

    assert (await services.batches.get(second.id)).state is BatchState.PLANNED
    assert await actions(uow_factory) == before


async def test_invalid_transitions_and_unknown_batches(
    services: Services, people: People, planned_batch: Batch
) -> None:
    with pytest.raises(InvalidTransitionError):
        await services.batches.complete(people.operator, planned_batch.id)
    with pytest.raises(NotFoundError):
        await services.batches.start(people.operator, planned_batch.id + 1)
    with pytest.raises(NotFoundError):
        await services.batches.get(planned_batch.id + 1)


@pytest.mark.parametrize(
    "case",
    [("B 1", 10, "batch number"), ("B-1", 0, "planned quantity")],
    ids=["bad-number", "zero-quantity"],
)
async def test_create_validates_input(
    services: Services,
    people: People,
    machine: Machine,
    product: Product,
    case: tuple[str, int, str],
) -> None:
    number, quantity, message = case
    with pytest.raises(ValidationError, match=message):
        await services.batches.create(
            people.operator,
            batch_number=number,
            product_id=product.id,
            machine_id=machine.id,
            planned_quantity=quantity,
        )


async def test_create_rejects_unknown_references_and_duplicates(
    services: Services, people: People, machine: Machine, product: Product, planned_batch: Batch
) -> None:
    with pytest.raises(NotFoundError, match="product"):
        await services.batches.create(
            people.operator,
            batch_number="B-0009",
            product_id=product.id + 1,
            machine_id=machine.id,
            planned_quantity=1,
        )
    with pytest.raises(ConflictError):
        await _create(services, people, machine, product, planned_batch.batch_number)


async def test_list_filters_by_state(
    services: Services, people: People, machine: Machine, product: Product, running_batch: Batch
) -> None:
    planned = await _create(services, people, machine, product, "B-0002")

    assert [b.id for b in await services.batches.list(state=BatchState.RUNNING)] == [
        running_batch.id
    ]
    assert {b.id for b in await services.batches.list(machine_id=machine.id)} == {
        running_batch.id,
        planned.id,
    }
