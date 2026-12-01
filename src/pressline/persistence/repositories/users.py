"""Users and ingest API keys."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from pressline.domain.errors import NotFoundError
from pressline.domain.models import ApiKey, Role, User
from pressline.persistence.repositories._common import integrity_errors_as_domain, require_utc
from pressline.persistence.tables import DbApiKey, DbUser


def _user(row: DbUser) -> User:
    return User(
        id=row.id,
        username=row.username,
        full_name=row.full_name,
        role=row.role,
        is_active=row.is_active,
        created_at=row.created_at,
    )


def _api_key(row: DbApiKey) -> ApiKey:
    return ApiKey(
        id=row.id,
        name=row.name,
        key_prefix=row.key_prefix,
        created_by=row.created_by,
        created_at=row.created_at,
        revoked_at=row.revoked_at,
    )


class SqlAlchemyUserRepository:
    """``UserRepository`` on the ``users`` table."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, user_id: int) -> User | None:
        row = await self._session.get(DbUser, user_id)
        return None if row is None else _user(row)

    async def get_by_username(self, username: str) -> User | None:
        row = await self._session.scalar(select(DbUser).where(DbUser.username == username))
        return None if row is None else _user(row)

    async def get_password_hash(self, user_id: int) -> str | None:
        return await self._session.scalar(select(DbUser.password_hash).where(DbUser.id == user_id))

    async def list(self) -> Sequence[User]:
        rows = await self._session.scalars(select(DbUser).order_by(DbUser.username))
        return [_user(row) for row in rows]

    async def add(self, *, username: str, full_name: str, password_hash: str, role: Role) -> User:
        statement = (
            insert(DbUser)
            .values(username=username, full_name=full_name, password_hash=password_hash, role=role)
            .returning(DbUser)
        )
        async with integrity_errors_as_domain(
            self._session, {}, f"username {username!r} is already taken"
        ):
            row = (await self._session.scalars(statement)).one()
        return _user(row)

    async def set_active(self, user_id: int, *, is_active: bool) -> User:
        statement = (
            update(DbUser)
            .where(DbUser.id == user_id)
            .values(is_active=is_active)
            .returning(DbUser)
            .execution_options(populate_existing=True)
        )
        row = await self._session.scalar(statement)
        if row is None:
            raise NotFoundError(f"user {user_id} does not exist")
        return _user(row)

    async def set_password_hash(self, user_id: int, password_hash: str) -> None:
        result = await self._session.execute(
            update(DbUser)
            .where(DbUser.id == user_id)
            .values(password_hash=password_hash)
            .returning(DbUser.id)
        )
        if result.scalar_one_or_none() is None:
            raise NotFoundError(f"user {user_id} does not exist")


class SqlAlchemyApiKeyRepository:
    """``ApiKeyRepository`` on the ``api_keys`` table. Only hashes are stored."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def add(self, *, name: str, key_prefix: str, key_hash: str, created_by: int) -> ApiKey:
        statement = (
            insert(DbApiKey)
            .values(name=name, key_prefix=key_prefix, key_hash=key_hash, created_by=created_by)
            .returning(DbApiKey)
        )
        async with integrity_errors_as_domain(self._session, {}, "API key already exists"):
            row = (await self._session.scalars(statement)).one()
        return _api_key(row)

    async def list(self) -> Sequence[ApiKey]:
        rows = await self._session.scalars(
            select(DbApiKey).order_by(DbApiKey.created_at.desc(), DbApiKey.id.desc())
        )
        return [_api_key(row) for row in rows]

    async def find_active_hashes(self, key_prefix: str) -> Sequence[tuple[ApiKey, str]]:
        rows = await self._session.scalars(
            select(DbApiKey)
            .where(DbApiKey.key_prefix == key_prefix, DbApiKey.revoked_at.is_(None))
            .order_by(DbApiKey.id)
        )
        return [(_api_key(row), row.key_hash) for row in rows]

    async def revoke(self, key_id: int, *, at: datetime) -> ApiKey:
        """Revoke a key. Revoking twice keeps the first revocation time."""
        statement = (
            update(DbApiKey)
            .where(DbApiKey.id == key_id)
            .values(revoked_at=func.coalesce(DbApiKey.revoked_at, require_utc(at)))
            .returning(DbApiKey)
            .execution_options(populate_existing=True)
        )
        row = await self._session.scalar(statement)
        if row is None:
            raise NotFoundError(f"API key {key_id} does not exist")
        return _api_key(row)
