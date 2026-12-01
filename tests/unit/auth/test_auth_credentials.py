"""CredentialCheck and require_role with an in-memory user store."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import cast

import pytest

from pressline.auth.passwords import FAST_INSECURE_PARAMETERS, PasswordHasher
from pressline.auth.service import CredentialCheck, CredentialFailure, require_role
from pressline.domain.errors import PermissionDeniedError
from pressline.domain.models import Role, User
from pressline.ports.repositories import UnitOfWork

T0 = datetime(2026, 1, 1, tzinfo=UTC)
QA = User(id=1, username="qa", full_name="Q A", role=Role.QA, is_active=True, created_at=T0)


class SpyHasher(PasswordHasher):
    """Records which hashes were verified."""

    def __init__(self) -> None:
        super().__init__(FAST_INSECURE_PARAMETERS)
        self.verified: list[str] = []
        self.outdated: set[str] = set()

    def verify(self, encoded_hash: str, secret: str) -> bool:
        self.verified.append(encoded_hash)
        return super().verify(encoded_hash, secret)

    def needs_rehash(self, encoded_hash: str) -> bool:
        return encoded_hash in self.outdated


class FakeUsers:
    def __init__(self, user: User, password_hash: str) -> None:
        self.user = user
        self.hashes = {user.id: password_hash}

    async def get_by_username(self, username: str) -> User | None:
        return self.user if username == self.user.username else None

    async def get_password_hash(self, user_id: int) -> str | None:
        return self.hashes.get(user_id)

    async def set_password_hash(self, user_id: int, password_hash: str) -> None:
        self.hashes[user_id] = password_hash


class FakeUow:
    def __init__(self, users: FakeUsers) -> None:
        self.users = users


@pytest.fixture
def hasher() -> SpyHasher:
    return SpyHasher()


@pytest.fixture
def users(hasher: SpyHasher) -> FakeUsers:
    return FakeUsers(QA, hasher.hash("qa-password"))


def _uow(users: FakeUsers) -> UnitOfWork:
    return cast(UnitOfWork, FakeUow(users))


async def test_valid_credentials(hasher: SpyHasher, users: FakeUsers) -> None:
    result = await CredentialCheck(hasher).check(_uow(users), "qa", "qa-password")
    assert result.failure is None
    assert result.verified_user == QA


async def test_wrong_password_names_the_user_but_does_not_verify_it(
    hasher: SpyHasher, users: FakeUsers
) -> None:
    result = await CredentialCheck(hasher).check(_uow(users), "qa", "nope")
    assert result.failure is CredentialFailure.WRONG_PASSWORD
    assert result.user == QA
    assert result.verified_user is None


async def test_unknown_user_still_costs_one_hash_verification(
    hasher: SpyHasher, users: FakeUsers
) -> None:
    check = CredentialCheck(hasher)
    hasher.verified.clear()

    result = await check.check(_uow(users), "ghost", "qa-password")

    assert result.failure is CredentialFailure.UNKNOWN_USER
    assert result.user is None
    assert len(hasher.verified) == 1
    assert hasher.verified[0] != users.hashes[QA.id]


async def test_inactive_user_is_rejected_after_password_check(
    hasher: SpyHasher, users: FakeUsers
) -> None:
    users.user = replace(QA, is_active=False)
    result = await CredentialCheck(hasher).check(_uow(users), "qa", "qa-password")
    assert result.failure is CredentialFailure.INACTIVE_USER


async def test_outdated_hash_is_replaced_on_success_only(
    hasher: SpyHasher, users: FakeUsers
) -> None:
    old_hash = users.hashes[QA.id]
    hasher.outdated.add(old_hash)
    check = CredentialCheck(hasher)

    await check.check(_uow(users), "qa", "wrong")
    assert users.hashes[QA.id] == old_hash

    await check.check(_uow(users), "qa", "qa-password")
    assert users.hashes[QA.id] != old_hash
    assert hasher.verify(users.hashes[QA.id], "qa-password")


def test_require_role_accepts_any_listed_role() -> None:
    require_role(QA, Role.OPERATOR, Role.QA)


def test_require_role_rejects_other_roles_and_inactive_users() -> None:
    with pytest.raises(PermissionDeniedError, match="needs role admin"):
        require_role(QA, Role.ADMIN)
    with pytest.raises(PermissionDeniedError, match="deactivated"):
        require_role(replace(QA, is_active=False), Role.QA)
