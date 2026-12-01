"""Ingest API keys: create (shown once), revoke, list, authenticate.

Key format: ``plk_<prefix>_<secret>``, for example
``plk_3f9a1c07_Vb0...``. The 8 hex character prefix is stored in clear and
indexed, so authentication finds the candidate row without scanning; the full
key is stored only as an argon2 hash. The plaintext exists exactly once: in
the return value of ``create``.
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from pressline.audit.service import AuditAction, AuditService, EntityType
from pressline.auth.passwords import PasswordHasher
from pressline.auth.service import require_role
from pressline.domain.errors import AuthenticationError, ConflictError
from pressline.domain.models import ApiKey, Role, User
from pressline.ports.clock import Clock
from pressline.ports.repositories import UnitOfWorkFactory
from pressline.services._common import clean_text, found

KEY_SCHEME: Final = "plk"
PREFIX_BYTES: Final = 4
SECRET_BYTES: Final = 32
_KEY_PATTERN: Final = re.compile(rf"{KEY_SCHEME}_(?P<prefix>[0-9a-f]{{{PREFIX_BYTES * 2}}})_[\w-]+")
INVALID_API_KEY: Final = "invalid or revoked API key"


@dataclass(frozen=True, slots=True)
class CreatedApiKey:
    """A freshly created key. ``plaintext`` must be shown to the admin once and then dropped."""

    api_key: ApiKey
    plaintext: str


def generate_api_key() -> tuple[str, str]:
    """Return ``(prefix, plaintext)`` of a new random key."""
    prefix = secrets.token_hex(PREFIX_BYTES)
    return prefix, f"{KEY_SCHEME}_{prefix}_{secrets.token_urlsafe(SECRET_BYTES)}"


def key_prefix(plaintext: str) -> str | None:
    """Return the lookup prefix of a well-formed key, ``None`` for anything else."""
    match = _KEY_PATTERN.fullmatch(plaintext.strip())
    return match.group("prefix") if match else None


class ApiKeyService:
    """Manages ingest API keys (admin) and authenticates ingest requests."""

    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        clock: Clock,
        audit: AuditService,
        hasher: PasswordHasher,
    ) -> None:
        self._uow_factory = uow_factory
        self._clock = clock
        self._audit = audit
        self._hasher = hasher

    async def create(self, actor: User, name: str) -> CreatedApiKey:
        """Create a key (admin only) and return it with its one-time plaintext."""
        require_role(actor, Role.ADMIN)
        name = clean_text(name, "API key name", max_length=100)
        prefix, plaintext = generate_api_key()
        key_hash = self._hasher.hash(plaintext)
        async with self._uow_factory() as uow:
            api_key = await uow.api_keys.add(
                name=name, key_prefix=prefix, key_hash=key_hash, created_by=actor.id
            )
            await self._audit.append(
                uow,
                actor=actor,
                action=AuditAction.API_KEY_CREATED,
                entity_type=EntityType.API_KEY,
                entity_id=api_key.id,
                payload={"name": name, "key_prefix": prefix},
            )
            await uow.commit()
        return CreatedApiKey(api_key=api_key, plaintext=plaintext)

    async def revoke(self, actor: User, key_id: int) -> ApiKey:
        """Revoke a key (admin only). Raises ``NotFoundError``, or ``ConflictError`` if revoked."""
        require_role(actor, Role.ADMIN)
        now = self._clock.now()
        async with self._uow_factory() as uow:
            # Keys are few (one per gateway), so reading the list is cheap.
            existing = {key.id: key for key in await uow.api_keys.list()}
            current = found(existing.get(key_id), f"API key {key_id}")
            if current.revoked_at is not None:
                raise ConflictError(f"API key {key_id} is already revoked")
            api_key = await uow.api_keys.revoke(key_id, at=now)
            await self._audit.append(
                uow,
                actor=actor,
                action=AuditAction.API_KEY_REVOKED,
                entity_type=EntityType.API_KEY,
                entity_id=api_key.id,
                payload={"name": api_key.name, "key_prefix": api_key.key_prefix},
                at=now,
            )
            await uow.commit()
        return api_key

    async def list(self, actor: User) -> Sequence[ApiKey]:
        """Return all keys, newest first, including revoked ones (admin only)."""
        require_role(actor, Role.ADMIN)
        async with self._uow_factory() as uow:
            return await uow.api_keys.list()

    async def authenticate(self, plaintext: str) -> ApiKey:
        """Return the active key matching ``plaintext`` or raise ``AuthenticationError``.

        Not audited: it runs for every pushed revolution, and a successful
        ingest is recorded by the data itself (``source = rest``).
        """
        prefix = key_prefix(plaintext)
        if prefix is None:
            raise AuthenticationError(INVALID_API_KEY)
        async with self._uow_factory() as uow:
            candidates = await uow.api_keys.find_active_hashes(prefix)
        for api_key, key_hash in candidates:
            if self._hasher.verify(key_hash, plaintext.strip()):
                return api_key
        raise AuthenticationError(INVALID_API_KEY)
