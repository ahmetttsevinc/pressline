"""User administration use cases (role ``admin``)."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Final

from pressline.audit.service import AuditAction, AuditService, EntityType
from pressline.auth.passwords import PasswordHasher
from pressline.auth.service import MAX_USERNAME_LENGTH, require_role
from pressline.domain.errors import ConflictError, ValidationError
from pressline.domain.models import Role, User
from pressline.ports.repositories import UnitOfWorkFactory
from pressline.services._common import clean_text, found

MIN_PASSWORD_LENGTH: Final = 8
MAX_PASSWORD_LENGTH: Final = 256
"""Upper bound so a request cannot make the server hash megabytes."""

_USERNAME_PATTERN: Final = re.compile(rf"[a-z0-9][a-z0-9._-]{{1,{MAX_USERNAME_LENGTH - 1}}}")


def validate_username(username: str) -> str:
    """Return the normalised (stripped, lower-case) username or raise ``ValidationError``.

    2 to 64 characters: lower-case letters, digits, ``.``, ``_`` and ``-``,
    starting with a letter or digit.
    """
    normalised = username.strip().lower()
    if not _USERNAME_PATTERN.fullmatch(normalised):
        raise ValidationError(
            f"username must be 2 to {MAX_USERNAME_LENGTH} characters of a-z, 0-9, '.', '_' "
            "or '-', starting with a letter or digit"
        )
    return normalised


def validate_password(password: str) -> None:
    """Enforce the password policy: 8 to 256 characters, not only whitespace."""
    if len(password) < MIN_PASSWORD_LENGTH or not password.strip():
        raise ValidationError(f"password must be at least {MIN_PASSWORD_LENGTH} characters long")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise ValidationError(f"password must be at most {MAX_PASSWORD_LENGTH} characters long")


class UserService:
    """Create, deactivate and list user accounts."""

    def __init__(
        self, uow_factory: UnitOfWorkFactory, audit: AuditService, hasher: PasswordHasher
    ) -> None:
        self._uow_factory = uow_factory
        self._audit = audit
        self._hasher = hasher

    async def create(
        self, actor: User, *, username: str, full_name: str, password: str, role: Role
    ) -> User:
        """Create an account (admin only). Raises ``ValidationError`` / ``ConflictError``."""
        require_role(actor, Role.ADMIN)
        username = validate_username(username)
        full_name = clean_text(full_name, "full name", max_length=120)
        validate_password(password)
        password_hash = self._hasher.hash(password)
        async with self._uow_factory() as uow:
            user = await uow.users.add(
                username=username, full_name=full_name, password_hash=password_hash, role=role
            )
            await self._audit.append(
                uow,
                actor=actor,
                action=AuditAction.USER_CREATED,
                entity_type=EntityType.USER,
                entity_id=user.id,
                payload={"username": user.username, "full_name": full_name, "role": role.value},
            )
            await uow.commit()
        return user

    async def deactivate(self, actor: User, user_id: int) -> User:
        """Deactivate an account (admin only, never one's own).

        Raises ``ConflictError`` if the account is already inactive. Users are
        never deleted: audit entries and signatures keep pointing at them.
        """
        require_role(actor, Role.ADMIN)
        if user_id == actor.id:
            raise ConflictError("you cannot deactivate your own account")
        async with self._uow_factory() as uow:
            target = found(await uow.users.get(user_id), f"user {user_id}")
            if not target.is_active:
                raise ConflictError(f"user {target.username} is already deactivated")
            user = await uow.users.set_active(user_id, is_active=False)
            await self._audit.append(
                uow,
                actor=actor,
                action=AuditAction.USER_DEACTIVATED,
                entity_type=EntityType.USER,
                entity_id=user.id,
                payload={"username": user.username},
            )
            await uow.commit()
        return user

    async def list(self, actor: User) -> Sequence[User]:
        """Return all users ordered by username (admin only)."""
        require_role(actor, Role.ADMIN)
        async with self._uow_factory() as uow:
            return await uow.users.list()
