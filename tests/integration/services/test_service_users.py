"""UserService: admin-only account management, password policy, auditing."""

from __future__ import annotations

import pytest
from tests.integration.services.service_helpers import People, actions, audit_entries

from pressline.audit.service import AuditAction
from pressline.domain.errors import ConflictError, PermissionDeniedError, ValidationError
from pressline.domain.models import Role
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory
from pressline.services import Services


async def test_admin_creates_user_who_can_log_in(
    services: Services, people: People, uow_factory: SqlAlchemyUnitOfWorkFactory
) -> None:
    user = await services.users.create(
        people.admin,
        username="  Nina.Op ",
        full_name=" Nina Operator ",
        password="long-enough",
        role=Role.OPERATOR,
    )

    assert user.username == "nina.op"
    assert user.full_name == "Nina Operator"
    assert await services.auth.login("nina.op", "long-enough", None) == user
    created = (await audit_entries(uow_factory))[0]
    assert created.action == AuditAction.USER_CREATED
    assert created.actor_user_id == people.admin.id
    assert created.payload == {
        "username": "nina.op",
        "full_name": "Nina Operator",
        "role": "operator",
    }


@pytest.mark.parametrize("password", ["short", "        ", "x" * 257])
async def test_password_policy_is_enforced(
    services: Services, people: People, password: str
) -> None:
    with pytest.raises(ValidationError, match="password"):
        await services.users.create(
            people.admin, username="nina", full_name="Nina", password=password, role=Role.QA
        )


async def test_duplicate_username_is_a_conflict(services: Services, people: People) -> None:
    with pytest.raises(ConflictError):
        await services.users.create(
            people.admin, username="qa", full_name="Other", password="long-enough", role=Role.QA
        )


@pytest.mark.parametrize("actor", ["operator", "qa"])
async def test_only_admin_manages_users(
    services: Services, people: People, uow_factory: SqlAlchemyUnitOfWorkFactory, actor: str
) -> None:
    acting = getattr(people, actor)
    with pytest.raises(PermissionDeniedError):
        await services.users.create(
            acting, username="nina", full_name="Nina", password="long-enough", role=Role.QA
        )
    with pytest.raises(PermissionDeniedError):
        await services.users.deactivate(acting, people.qa2.id)
    with pytest.raises(PermissionDeniedError):
        await services.users.list(acting)
    assert await actions(uow_factory) == []


async def test_deactivate_is_audited_and_not_repeatable(
    services: Services, people: People, uow_factory: SqlAlchemyUnitOfWorkFactory
) -> None:
    user = await services.users.deactivate(people.admin, people.qa2.id)

    assert not user.is_active
    assert await actions(uow_factory) == [AuditAction.USER_DEACTIVATED]
    with pytest.raises(ConflictError, match="already deactivated"):
        await services.users.deactivate(people.admin, people.qa2.id)


async def test_admin_cannot_deactivate_own_account(services: Services, people: People) -> None:
    with pytest.raises(ConflictError, match="own account"):
        await services.users.deactivate(people.admin, people.admin.id)


async def test_list_returns_all_users(services: Services, people: People) -> None:
    usernames = [user.username for user in await services.users.list(people.admin)]
    assert usernames == ["admin", "operator", "qa", "qa2"]
