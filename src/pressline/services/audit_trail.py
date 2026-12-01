"""Audit trail reads for QA and admins: browse entries, verify the chain."""

from __future__ import annotations

from dataclasses import dataclass

from pressline.audit.chain import VerificationResult
from pressline.audit.service import AuditService
from pressline.auth.service import require_role
from pressline.domain.models import AuditEntry, Role, User
from pressline.ports.repositories import UnitOfWorkFactory

MAX_PAGE_SIZE = 500


@dataclass(frozen=True, slots=True)
class AuditPage:
    """One page of entries, newest first. Pass ``next_before_id`` to get the next page."""

    entries: tuple[AuditEntry, ...]
    next_before_id: int | None


class AuditTrailService:
    """Role-checked access to the audit trail (``qa`` and ``admin``)."""

    def __init__(self, uow_factory: UnitOfWorkFactory, audit: AuditService) -> None:
        self._uow_factory = uow_factory
        self._audit = audit

    async def list_entries(
        self,
        actor: User,
        *,
        entity_type: str | None = None,
        entity_id: str | None = None,
        before_id: int | None = None,
        limit: int = 100,
    ) -> AuditPage:
        """Return a page of entries, newest first, optionally for one entity (keyset paging)."""
        require_role(actor, Role.QA, Role.ADMIN)
        page_size = max(1, min(limit, MAX_PAGE_SIZE))
        async with self._uow_factory() as uow:
            # One extra row tells whether another page exists.
            rows = await uow.audit.list(
                entity_type=entity_type,
                entity_id=entity_id,
                before_id=before_id,
                limit=page_size + 1,
            )
        entries = tuple(rows[:page_size])
        has_more = len(rows) > page_size
        return AuditPage(entries=entries, next_before_id=entries[-1].id if has_more else None)

    async def verify(self, actor: User) -> VerificationResult:
        """Verify the whole hash chain."""
        require_role(actor, Role.QA, Role.ADMIN)
        return await self._audit.verify(self._uow_factory)
