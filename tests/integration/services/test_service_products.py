"""ProductService: admin-only writes, validation, before/after diff in the audit trail."""

from __future__ import annotations

from dataclasses import replace

import pytest
from tests.integration.services.service_helpers import PARA_500, People, actions, audit_entries

from pressline.audit.service import AuditAction
from pressline.domain.errors import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory
from pressline.services import Services


async def test_admin_creates_product_and_it_is_audited(
    services: Services, people: People, uow_factory: SqlAlchemyUnitOfWorkFactory
) -> None:
    product = await services.products.create(people.admin, replace(PARA_500, code=" PARA-500 "))

    assert product.code == "PARA-500"
    assert await services.products.get(product.id) == product
    assert [p.code for p in await services.products.list()] == ["PARA-500"]
    [entry] = await audit_entries(uow_factory)
    assert entry.action == AuditAction.PRODUCT_CREATED
    assert entry.payload["after"]["weight_usl_mg"] == 525.0


async def test_update_audits_a_diff_of_changed_fields(
    services: Services, people: People, uow_factory: SqlAlchemyUnitOfWorkFactory
) -> None:
    product = await services.products.create(people.admin, PARA_500)

    updated = await services.products.update(
        people.admin, product.id, replace(PARA_500, weight_usl_mg=524.5, name="Paracetamol")
    )

    assert updated.weight_usl_mg == 524.5
    entry = (await audit_entries(uow_factory))[-1]
    assert entry.action == AuditAction.PRODUCT_UPDATED
    assert entry.payload == {
        "code": "PARA-500",
        "changes": {
            "name": {"before": "Paracetamol 500 mg", "after": "Paracetamol"},
            "weight_usl_mg": {"before": 525.0, "after": 524.5},
        },
    }


async def test_update_without_changes_writes_nothing(
    services: Services, people: People, uow_factory: SqlAlchemyUnitOfWorkFactory
) -> None:
    product = await services.products.create(people.admin, PARA_500)

    assert await services.products.update(people.admin, product.id, PARA_500) == product
    assert await actions(uow_factory) == [AuditAction.PRODUCT_CREATED]


async def test_invalid_fields_are_rejected(services: Services, people: People) -> None:
    with pytest.raises(ValidationError):
        await services.products.create(people.admin, replace(PARA_500, weight_lsl_mg=510.0))


async def test_duplicate_code_and_unknown_product(services: Services, people: People) -> None:
    product = await services.products.create(people.admin, PARA_500)
    with pytest.raises(ConflictError):
        await services.products.create(people.admin, PARA_500)
    with pytest.raises(NotFoundError):
        await services.products.update(people.admin, product.id + 1, PARA_500)
    with pytest.raises(NotFoundError):
        await services.products.get(product.id + 1)


@pytest.mark.parametrize("actor", ["operator", "qa"])
async def test_only_admin_writes_products(services: Services, people: People, actor: str) -> None:
    product = await services.products.create(people.admin, PARA_500)
    with pytest.raises(PermissionDeniedError):
        await services.products.create(getattr(people, actor), replace(PARA_500, code="X-1"))
    with pytest.raises(PermissionDeniedError):
        await services.products.update(getattr(people, actor), product.id, PARA_500)
