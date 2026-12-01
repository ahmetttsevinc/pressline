"""AuthService: login / logout auditing, failure handling, rehash, session lookups."""

from __future__ import annotations

import pytest
from tests.integration.services.service_helpers import PASSWORDS, People, audit_entries

from pressline.audit.service import AuditAction
from pressline.auth.passwords import PasswordHasher
from pressline.auth.service import INVALID_CREDENTIALS, AuthService
from pressline.domain.errors import AuthenticationError, PermissionDeniedError
from pressline.domain.models import Role
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory
from pressline.services import Services


async def test_login_returns_user_and_audits_success(
    services: Services, people: People, uow_factory: SqlAlchemyUnitOfWorkFactory
) -> None:
    user = await services.auth.login("operator", PASSWORDS["operator"], "10.0.0.5")

    assert user == people.operator
    [entry] = await audit_entries(uow_factory)
    assert entry.action == AuditAction.LOGIN_SUCCESS
    assert entry.actor_user_id == people.operator.id
    assert entry.entity_id == str(people.operator.id)
    assert entry.payload == {"username": "operator", "client_ip": "10.0.0.5"}


@pytest.mark.parametrize(
    ("username", "password", "reason"),
    [
        ("operator", "wrong-password", "wrong_password"),
        ("nobody", "whatever-password", "unknown_user"),
    ],
)
@pytest.mark.usefixtures("people")
async def test_failed_login_is_audited_with_attempted_username(
    services: Services,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    username: str,
    password: str,
    reason: str,
) -> None:
    with pytest.raises(AuthenticationError, match=INVALID_CREDENTIALS):
        await services.auth.login(username, password, "10.0.0.5")

    [entry] = await audit_entries(uow_factory)
    assert entry.action == AuditAction.LOGIN_FAILURE
    assert entry.actor_user_id is None
    assert entry.actor_label == f"login:{username}"
    assert entry.payload == {"username": username, "client_ip": "10.0.0.5", "reason": reason}


async def test_deactivated_user_cannot_log_in(
    services: Services, people: People, uow_factory: SqlAlchemyUnitOfWorkFactory
) -> None:
    await services.users.deactivate(people.admin, people.qa.id)

    with pytest.raises(AuthenticationError):
        await services.auth.login("qa", PASSWORDS["qa"], None)

    last = (await audit_entries(uow_factory))[-1]
    assert last.action == AuditAction.LOGIN_FAILURE
    assert last.payload["reason"] == "inactive_user"
    assert last.entity_id == str(people.qa.id)


async def test_login_upgrades_hash_made_with_outdated_parameters(
    services: Services, people: People, uow_factory: SqlAlchemyUnitOfWorkFactory
) -> None:
    from argon2 import Parameters, Type  # noqa: PLC0415 - only this test needs them

    old_params = Parameters(
        type=Type.ID,
        version=19,
        salt_len=8,
        hash_len=8,
        time_cost=1,
        memory_cost=16,
        parallelism=1,
    )
    old_hash = PasswordHasher(old_params).hash(PASSWORDS["qa"])
    async with uow_factory() as uow:
        await uow.users.set_password_hash(people.qa.id, old_hash)
        await uow.commit()

    await services.auth.login("qa", PASSWORDS["qa"], None)

    async with uow_factory() as uow:
        new_hash = await uow.users.get_password_hash(people.qa.id)
    assert new_hash is not None
    assert new_hash != old_hash
    assert (await services.auth.login("qa", PASSWORDS["qa"], None)) == people.qa


async def test_reauthenticate_checks_credentials_without_auditing(
    services: Services, people: People, uow_factory: SqlAlchemyUnitOfWorkFactory
) -> None:
    assert await services.auth.reauthenticate("qa", PASSWORDS["qa"]) == people.qa
    with pytest.raises(AuthenticationError):
        await services.auth.reauthenticate("qa", PASSWORDS["qa2"])
    assert await audit_entries(uow_factory) == []


async def test_logout_is_audited(
    services: Services, people: People, uow_factory: SqlAlchemyUnitOfWorkFactory
) -> None:
    await services.auth.logout(people.qa, "10.0.0.9")

    [entry] = await audit_entries(uow_factory)
    assert entry.action == AuditAction.LOGOUT
    assert entry.actor_user_id == people.qa.id


async def test_get_active_user_rejects_deactivated_and_unknown_users(
    services: Services, people: People
) -> None:
    assert await services.auth.get_active_user(people.qa.id) == people.qa
    await services.users.deactivate(people.admin, people.qa.id)
    with pytest.raises(AuthenticationError):
        await services.auth.get_active_user(people.qa.id)
    with pytest.raises(AuthenticationError):
        await services.auth.get_active_user(people.qa.id + 1000)


async def test_require_role(people: People) -> None:
    AuthService.require_role(people.qa, Role.QA, Role.ADMIN)
    with pytest.raises(PermissionDeniedError):
        AuthService.require_role(people.operator, Role.QA, Role.ADMIN)
