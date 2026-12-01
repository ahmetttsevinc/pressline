"""Audit trail service: append entries inside a business transaction, verify the chain.

Appending is deliberately *not* a transaction of its own. Every use case calls
``AuditService.append(uow, ...)`` with the unit of work that also carries its
business change, so the change and its audit entry commit together or not at
all. There is no window in which a batch is RELEASED without the entry that
says who released it, and no entry for a change that was rolled back.

The append protocol (``lock_chain`` -> ``last`` -> ``next_id`` -> ``add``)
holds a transaction-scoped advisory lock from the moment the head is read
until commit, so concurrent writers queue up instead of forking the chain.
Consequence for callers: append as late as possible in the transaction, after
the slow work, because the lock serialises all audited writes.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from enum import StrEnum
from typing import Any

from pressline.audit import chain
from pressline.audit.chain import VerificationResult
from pressline.domain.models import AuditEntry, User
from pressline.ports.clock import Clock
from pressline.ports.repositories import UnitOfWork, UnitOfWorkFactory

SYSTEM_ACTOR_LABEL = "system"
"""``actor_label`` of entries written by the platform itself (seed, reset, ingest)."""


class AuditAction(StrEnum):
    """Names of audited actions (the ``action`` column)."""

    LOGIN_SUCCESS = "LOGIN_SUCCESS"
    LOGIN_FAILURE = "LOGIN_FAILURE"
    LOGOUT = "LOGOUT"
    USER_CREATED = "USER_CREATED"
    USER_DEACTIVATED = "USER_DEACTIVATED"
    API_KEY_CREATED = "API_KEY_CREATED"
    API_KEY_REVOKED = "API_KEY_REVOKED"
    MACHINE_CREATED = "MACHINE_CREATED"
    PRODUCT_CREATED = "PRODUCT_CREATED"
    PRODUCT_UPDATED = "PRODUCT_UPDATED"
    BATCH_CREATED = "BATCH_CREATED"
    BATCH_STARTED = "BATCH_STARTED"
    BATCH_COMPLETED = "BATCH_COMPLETED"
    BATCH_SIGNED = "BATCH_SIGNED"
    SIGNATURE_FAILED = "SIGNATURE_FAILED"
    ALARM_ACKNOWLEDGED = "ALARM_ACKNOWLEDGED"
    CSV_IMPORTED = "CSV_IMPORTED"
    SYSTEM_RESET = "SYSTEM_RESET"


class EntityType(StrEnum):
    """Kinds of entities an audit entry refers to (the ``entity_type`` column)."""

    USER = "user"
    API_KEY = "api_key"
    MACHINE = "machine"
    PRODUCT = "product"
    BATCH = "batch"
    ALARM = "alarm"
    MEASUREMENTS = "measurements"
    SYSTEM = "system"


class AuditService:
    """Writes audit entries into a caller's unit of work and verifies the stored chain."""

    def __init__(self, clock: Clock, *, verify_page_size: int = 1000) -> None:
        if verify_page_size < 1:
            raise ValueError("verify_page_size must be at least 1")
        self._clock = clock
        self._page_size = verify_page_size

    async def append(
        self,
        uow: UnitOfWork,
        *,
        actor: User | None,
        action: str,
        entity_type: str,
        entity_id: str | int,
        payload: Mapping[str, Any],
        actor_label: str | None = None,
        at: datetime | None = None,
    ) -> AuditEntry:
        """Append one entry to the chain within ``uow`` and return it (not yet committed).

        ``actor_label`` defaults to the actor's username, or ``"system"``
        without an actor. ``at`` defaults to the clock's now; pass the
        timestamp of the business change so both carry the same instant.
        The caller commits ``uow``; until then the chain lock is held.
        """
        label = actor_label or (actor.username if actor is not None else SYSTEM_ACTOR_LABEL)
        await uow.audit.lock_chain()
        head = await uow.audit.last()
        entry = chain.build_entry(
            entry_id=await uow.audit.next_id(),
            ts=at if at is not None else self._clock.now(),
            actor_user_id=actor.id if actor is not None else None,
            actor_label=label,
            action=str(action),
            entity_type=str(entity_type),
            entity_id=str(entity_id),
            payload=payload,
            prev_hash=head.hash if head is not None else chain.GENESIS_HASH,
        )
        await uow.audit.add(entry)
        return entry

    async def verify(self, uow_factory: UnitOfWorkFactory) -> VerificationResult:
        """Verify the whole stored chain, reading it in pages of ``verify_page_size``.

        Memory use is bounded by the page size, whatever the chain length.
        ``checked`` is the total over all pages; on a break the result names
        the first broken entry and why it is broken.
        """
        checked = 0
        prev_hash = chain.GENESIS_HASH
        after_id = 0
        async with uow_factory() as uow:
            while True:
                page = await uow.audit.list_ascending(after_id=after_id, limit=self._page_size)
                if not page:
                    break
                result = chain.verify(page, prev_hash=prev_hash)
                checked += result.checked
                if not result.ok:
                    return VerificationResult(
                        ok=False,
                        checked=checked,
                        first_broken_id=result.first_broken_id,
                        reason=result.reason,
                        last_hash=result.last_hash,
                    )
                prev_hash = result.last_hash
                after_id = page[-1].id
        return VerificationResult(
            ok=True, checked=checked, first_broken_id=None, reason=None, last_hash=prev_hash
        )
