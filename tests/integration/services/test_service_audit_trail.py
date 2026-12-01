"""AuditTrailService (role-checked browsing and verification) and MachineService reads."""

from __future__ import annotations

import pytest
from tests.integration.services.service_helpers import People

from pressline.audit.service import EntityType
from pressline.domain.errors import NotFoundError, PermissionDeniedError
from pressline.domain.models import Machine
from pressline.services import Services


async def test_entries_are_paged_newest_first(services: Services, people: People) -> None:
    for _ in range(5):
        await services.auth.logout(people.operator, None)

    first = await services.audit_trail.list_entries(people.qa, limit=2)
    second = await services.audit_trail.list_entries(
        people.qa, before_id=first.next_before_id, limit=2
    )
    last = await services.audit_trail.list_entries(
        people.qa, before_id=second.next_before_id, limit=2
    )

    ids = [e.id for page in (first, second, last) for e in page.entries]
    assert ids == sorted(ids, reverse=True)
    assert len(ids) == 5
    assert last.next_before_id is None


async def test_entries_can_be_filtered_by_entity(services: Services, people: People) -> None:
    await services.auth.logout(people.operator, None)
    await services.auth.logout(people.qa2, None)

    page = await services.audit_trail.list_entries(
        people.admin, entity_type=EntityType.USER, entity_id=str(people.qa2.id)
    )

    assert [e.actor_user_id for e in page.entries] == [people.qa2.id]


async def test_verify_reports_intact_chain(services: Services, people: People) -> None:
    await services.auth.logout(people.operator, None)

    result = await services.audit_trail.verify(people.qa)

    assert result.ok
    assert result.checked == 1


async def test_operator_cannot_read_the_audit_trail(services: Services, people: People) -> None:
    with pytest.raises(PermissionDeniedError):
        await services.audit_trail.list_entries(people.operator)
    with pytest.raises(PermissionDeniedError):
        await services.audit_trail.verify(people.operator)


async def test_machines_are_listed_and_found_by_code(services: Services, machine: Machine) -> None:
    assert await services.machines.list() == [machine]
    assert await services.machines.get_by_code("PRESS01") == machine
    with pytest.raises(NotFoundError):
        await services.machines.get_by_code("PRESS99")
