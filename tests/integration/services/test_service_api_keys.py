"""ApiKeyService: one-time plaintext, hashed storage, authentication, revocation."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tests.integration.services.service_helpers import People, actions

from pressline.audit.service import AuditAction
from pressline.domain.errors import (
    AuthenticationError,
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
)
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory
from pressline.services import Services


async def test_created_key_authenticates_and_is_stored_only_hashed(
    services: Services,
    people: People,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    clean_db: AsyncEngine,
) -> None:
    created = await services.api_keys.create(people.admin, " line-1 gateway ")

    assert created.plaintext.startswith(f"plk_{created.api_key.key_prefix}_")
    assert created.api_key.name == "line-1 gateway"
    assert await services.api_keys.authenticate(created.plaintext) == created.api_key
    async with clean_db.connect() as connection:
        stored = await connection.scalar(text("SELECT key_hash FROM api_keys"))
    assert created.plaintext not in stored
    assert stored.startswith("$argon2id$")
    assert await actions(uow_factory) == [AuditAction.API_KEY_CREATED]


@pytest.mark.parametrize("candidate", ["", "garbage", "plk_zz_secret", "Bearer plk_x"])
async def test_malformed_keys_are_rejected(services: Services, candidate: str) -> None:
    with pytest.raises(AuthenticationError):
        await services.api_keys.authenticate(candidate)


async def test_wrong_secret_with_valid_prefix_is_rejected(
    services: Services, people: People
) -> None:
    created = await services.api_keys.create(people.admin, "gateway")
    forged = created.plaintext[:-4] + "AAAA"
    with pytest.raises(AuthenticationError):
        await services.api_keys.authenticate(forged)


async def test_revoked_key_no_longer_authenticates(
    services: Services, people: People, uow_factory: SqlAlchemyUnitOfWorkFactory
) -> None:
    created = await services.api_keys.create(people.admin, "gateway")

    revoked = await services.api_keys.revoke(people.admin, created.api_key.id)

    assert revoked.revoked_at is not None
    with pytest.raises(AuthenticationError):
        await services.api_keys.authenticate(created.plaintext)
    with pytest.raises(ConflictError):
        await services.api_keys.revoke(people.admin, created.api_key.id)
    with pytest.raises(NotFoundError):
        await services.api_keys.revoke(people.admin, created.api_key.id + 99)
    assert await actions(uow_factory) == [AuditAction.API_KEY_CREATED, AuditAction.API_KEY_REVOKED]
    assert [key.id for key in await services.api_keys.list(people.admin)] == [created.api_key.id]


async def test_only_admin_manages_api_keys(services: Services, people: People) -> None:
    created = await services.api_keys.create(people.admin, "gateway")
    with pytest.raises(PermissionDeniedError):
        await services.api_keys.create(people.operator, "mine")
    with pytest.raises(PermissionDeniedError):
        await services.api_keys.revoke(people.qa, created.api_key.id)
    with pytest.raises(PermissionDeniedError):
        await services.api_keys.list(people.operator)
