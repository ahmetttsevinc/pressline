"""UserRepository and ApiKeyRepository against PostgreSQL."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from pressline.domain.errors import ConflictError, NotFoundError
from pressline.domain.models import Role, User
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory


async def test_add_and_read_user(uow_factory: SqlAlchemyUnitOfWorkFactory) -> None:
    async with uow_factory() as uow:
        created = await uow.users.add(
            username="quinn", full_name="Quinn QA", password_hash="argon2-hash", role=Role.QA
        )
        await uow.commit()

    async with uow_factory() as uow:
        assert await uow.users.get(created.id) == created
        assert await uow.users.get_by_username("quinn") == created
        assert await uow.users.get_password_hash(created.id) == "argon2-hash"
        assert await uow.users.get(created.id + 1) is None
        assert await uow.users.get_by_username("nobody") is None
        assert await uow.users.get_password_hash(created.id + 1) is None

    assert created.role is Role.QA
    assert created.is_active
    assert created.created_at.utcoffset() == timedelta(0)


async def test_list_users_is_ordered_by_username(uow_factory: SqlAlchemyUnitOfWorkFactory) -> None:
    async with uow_factory() as uow:
        for name in ("zoe", "adam", "maria"):
            await uow.users.add(username=name, full_name=name, password_hash="h", role=Role.ADMIN)
        await uow.commit()
        assert [u.username for u in await uow.users.list()] == ["adam", "maria", "zoe"]


async def test_duplicate_username_conflicts_and_keeps_transaction_usable(
    uow_factory: SqlAlchemyUnitOfWorkFactory, user: User
) -> None:
    async with uow_factory() as uow:
        with pytest.raises(ConflictError, match="already taken"):
            await uow.users.add(
                username=user.username, full_name="Copy", password_hash="h", role=Role.QA
            )
        other = await uow.users.add(
            username="other", full_name="Other", password_hash="h", role=Role.QA
        )
        await uow.commit()

    async with uow_factory() as uow:
        assert await uow.users.get(other.id) == other


async def test_set_active_and_password_hash(
    uow_factory: SqlAlchemyUnitOfWorkFactory, user: User
) -> None:
    async with uow_factory() as uow:
        assert (await uow.users.get(user.id)) == user  # load into the session first
        deactivated = await uow.users.set_active(user.id, is_active=False)
        assert not deactivated.is_active
        assert await uow.users.get(user.id) == deactivated
        await uow.users.set_password_hash(user.id, "new-hash")
        await uow.commit()

    async with uow_factory() as uow:
        assert await uow.users.get_password_hash(user.id) == "new-hash"
        with pytest.raises(NotFoundError):
            await uow.users.set_active(user.id + 100, is_active=True)
        with pytest.raises(NotFoundError):
            await uow.users.set_password_hash(user.id + 100, "x")


async def test_api_keys_lookup_by_prefix_excludes_revoked(
    uow_factory: SqlAlchemyUnitOfWorkFactory, user: User
) -> None:
    async with uow_factory() as uow:
        first = await uow.api_keys.add(
            name="line-1", key_prefix="pl_abc", key_hash="hash-1", created_by=user.id
        )
        second = await uow.api_keys.add(
            name="line-2", key_prefix="pl_abc", key_hash="hash-2", created_by=user.id
        )
        await uow.api_keys.add(
            name="other", key_prefix="pl_xyz", key_hash="hash-3", created_by=user.id
        )
        await uow.commit()

    revoked_at = datetime(2026, 3, 2, 9, 30, tzinfo=timezone(timedelta(hours=1)))
    async with uow_factory() as uow:
        revoked = await uow.api_keys.revoke(first.id, at=revoked_at)
        again = await uow.api_keys.revoke(first.id, at=revoked_at + timedelta(days=1))
        active = await uow.api_keys.find_active_hashes("pl_abc")
        listed = await uow.api_keys.list()
        await uow.commit()

    assert revoked.revoked_at == revoked_at
    assert revoked.revoked_at is not None
    assert revoked.revoked_at.tzinfo == UTC
    assert again.revoked_at == revoked_at, "revoking twice keeps the first revocation"
    assert active == [(second, "hash-2")]
    assert {key.name for key in listed} == {"line-1", "line-2", "other"}


async def test_revoke_unknown_key_raises(uow_factory: SqlAlchemyUnitOfWorkFactory) -> None:
    async with uow_factory() as uow:
        with pytest.raises(NotFoundError):
            await uow.api_keys.revoke(42, at=datetime.now(UTC))


async def test_naive_timestamps_are_rejected(
    uow_factory: SqlAlchemyUnitOfWorkFactory, user: User
) -> None:
    async with uow_factory() as uow:
        key = await uow.api_keys.add(name="k", key_prefix="p", key_hash="h", created_by=user.id)
        with pytest.raises(ValueError, match="timezone-aware"):
            await uow.api_keys.revoke(key.id, at=datetime(2026, 1, 1))
