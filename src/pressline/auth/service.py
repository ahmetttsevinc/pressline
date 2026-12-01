"""Authentication use cases: login, logout, re-authentication and role checks.

Credential checks are written to resist two cheap attacks:

- *Username enumeration by timing.* For an unknown username the password is
  still verified, against a dummy hash made with the same parameters, so the
  response time does not reveal whether the account exists.
- *Username enumeration by message.* Every failure raises the same
  ``AuthenticationError`` text; only the audit trail records the real reason.

Session handling (cookies, CSRF) belongs to the web layer; this module only
answers "who is this?" and "may they do that?".
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from pressline.audit.service import AuditAction, AuditService, EntityType
from pressline.auth.passwords import PasswordHasher
from pressline.domain.errors import AuthenticationError, PermissionDeniedError
from pressline.domain.models import Role, User
from pressline.ports.repositories import UnitOfWork, UnitOfWorkFactory

INVALID_CREDENTIALS: Final = "invalid username or password"
"""The one message every failed credential check carries."""

MAX_USERNAME_LENGTH: Final = 64
"""Longer usernames cannot exist (see ``services.users``); they are cut in audit entries."""


def require_role(user: User, *roles: Role) -> None:
    """Raise ``PermissionDeniedError`` unless ``user`` is active and has one of ``roles``."""
    if not user.is_active:
        raise PermissionDeniedError(f"user {user.username} is deactivated")
    if user.role not in roles:
        allowed = ", ".join(role.value for role in roles)
        raise PermissionDeniedError(
            f"this action needs role {allowed}; user {user.username} is {user.role.value}"
        )


class CredentialFailure(StrEnum):
    """Why a credential check failed. Recorded in the audit trail, never shown to the user."""

    UNKNOWN_USER = "unknown_user"
    WRONG_PASSWORD = "wrong_password"  # noqa: S105 - a reason code, not a secret
    INACTIVE_USER = "inactive_user"


@dataclass(frozen=True, slots=True)
class CredentialResult:
    """Outcome of a credential check: ``failure is None`` means the pair is valid."""

    user: User | None
    failure: CredentialFailure | None

    @property
    def verified_user(self) -> User | None:
        """The user, if and only if the credentials are valid."""
        return self.user if self.failure is None else None


class CredentialCheck:
    """Verifies a username/password pair inside a caller's unit of work.

    Shared by login and electronic signatures. A successful check upgrades a
    hash made with outdated argon2 parameters (written in the caller's
    transaction).
    """

    def __init__(self, hasher: PasswordHasher) -> None:
        self._hasher = hasher
        # Verified against when the user does not exist, to equalise timing.
        self._dummy_hash = hasher.hash(secrets.token_urlsafe(16))

    async def check(self, uow: UnitOfWork, username: str, password: str) -> CredentialResult:
        """Verify ``username``/``password``; never raises for bad credentials."""
        user = await uow.users.get_by_username(username)
        stored_hash = await uow.users.get_password_hash(user.id) if user is not None else None
        matches = self._hasher.verify(stored_hash or self._dummy_hash, password)
        if user is None or stored_hash is None:
            return CredentialResult(None, CredentialFailure.UNKNOWN_USER)
        if not matches:
            return CredentialResult(user, CredentialFailure.WRONG_PASSWORD)
        if not user.is_active:
            return CredentialResult(user, CredentialFailure.INACTIVE_USER)
        if self._hasher.needs_rehash(stored_hash):
            await uow.users.set_password_hash(user.id, self._hasher.hash(password))
        return CredentialResult(user, None)


class AuthService:
    """Login, logout, re-authentication for signatures and role checks."""

    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        audit: AuditService,
        hasher: PasswordHasher,
    ) -> None:
        self._uow_factory = uow_factory
        self._audit = audit
        self._credentials = CredentialCheck(hasher)

    @property
    def credentials(self) -> CredentialCheck:
        """The credential checker, for use cases that re-authenticate in their own transaction."""
        return self._credentials

    async def login(self, username: str, password: str, client_ip: str | None) -> User:
        """Check credentials and return the user; audit the attempt either way.

        Raises ``AuthenticationError`` (same message for every cause) if the
        user is unknown, the password is wrong or the account is deactivated.
        """
        attempted = username[:MAX_USERNAME_LENGTH]
        async with self._uow_factory() as uow:
            result = await self._credentials.check(uow, username, password)
            user = result.verified_user
            payload: dict[str, object] = {"username": attempted, "client_ip": client_ip}
            if result.failure is not None:
                payload["reason"] = result.failure.value
            await self._audit.append(
                uow,
                actor=user,
                # A failed attempt has no proven actor: label it with what was typed.
                actor_label=None if user is not None else f"login:{attempted}",
                action=AuditAction.LOGIN_SUCCESS if user else AuditAction.LOGIN_FAILURE,
                entity_type=EntityType.USER,
                entity_id=result.user.id if result.user is not None else "unknown",
                payload=payload,
            )
            await uow.commit()
        if user is None:
            raise AuthenticationError(INVALID_CREDENTIALS)
        return user

    async def logout(self, user: User, client_ip: str | None) -> None:
        """Audit the end of a session. The web layer clears the session itself."""
        async with self._uow_factory() as uow:
            await self._audit.append(
                uow,
                actor=user,
                action=AuditAction.LOGOUT,
                entity_type=EntityType.USER,
                entity_id=user.id,
                payload={"username": user.username, "client_ip": client_ip},
            )
            await uow.commit()

    async def reauthenticate(self, username: str, password: str) -> User:
        """Check both signature components and return the user, without auditing.

        Callers that act on the result (``SignatureService``) audit the outcome
        together with their own change. Raises ``AuthenticationError``.
        """
        async with self._uow_factory() as uow:
            result = await self._credentials.check(uow, username, password)
            await uow.commit()
        if result.verified_user is None:
            raise AuthenticationError(INVALID_CREDENTIALS)
        return result.verified_user

    async def get_active_user(self, user_id: int) -> User:
        """Return the user behind a session, or raise ``AuthenticationError``.

        The web layer calls this on every request, so a deactivated account
        loses access immediately instead of when its session cookie expires.
        """
        async with self._uow_factory() as uow:
            user = await uow.users.get(user_id)
        if user is None or not user.is_active:
            raise AuthenticationError("session user no longer exists or is deactivated")
        return user

    @staticmethod
    def require_role(user: User, *roles: Role) -> None:
        """Raise ``PermissionDeniedError`` unless ``user`` is active and has one of ``roles``."""
        require_role(user, *roles)
