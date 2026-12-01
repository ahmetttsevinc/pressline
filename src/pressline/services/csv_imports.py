"""CSV import use cases: who may import into which batch, and the audit record.

Parsing the file and pushing its revolutions through the ingest pipeline is
done by the caller (the web layer owns the upload and the adapter); this
module holds the rules around it:

- only ``operator`` and ``admin`` import historical data,
- a decided batch (RELEASED / REJECTED) accepts no more data, because its
  signature attests to exactly the data it had when it was signed,
- every import that reached the pipeline is audited as ``CSV_IMPORTED`` with
  the file name, its SHA-256 and the row and revolution counts (PRD 11.2).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Final

from pressline.audit.service import AuditAction, AuditService, EntityType
from pressline.auth.service import require_role
from pressline.domain.errors import ConflictError
from pressline.domain.models import AuditEntry, Batch, BatchState, Role, User
from pressline.ports.repositories import UnitOfWorkFactory
from pressline.services._common import found

DECIDED_STATES: Final = frozenset({BatchState.RELEASED, BatchState.REJECTED})


@dataclass(frozen=True, slots=True)
class CsvImportSummary:
    """What an import did, as recorded in the audit trail.

    Row counts come from the CSV parser; revolution counts combine the
    parser's rejections with the pipeline's outcome per revolution.
    """

    file_name: str
    sha256: str
    size_bytes: int
    rows_total: int
    rows_ok: int
    rows_rejected: int
    revolutions_accepted: int
    revolutions_duplicate: int
    revolutions_rejected: int


class CsvImportService:
    """Authorises CSV imports into a batch and audits them."""

    def __init__(self, uow_factory: UnitOfWorkFactory, audit: AuditService) -> None:
        self._uow_factory = uow_factory
        self._audit = audit

    async def target_batch(self, actor: User, batch_id: int) -> Batch:
        """Return the batch to import into, after checking role and batch state.

        Raises ``PermissionDeniedError`` (not operator / admin),
        ``NotFoundError`` or ``ConflictError`` (the batch is already decided).
        """
        require_role(actor, Role.OPERATOR, Role.ADMIN)
        async with self._uow_factory() as uow:
            batch = found(await uow.batches.get(batch_id), f"batch {batch_id}")
        if batch.state in DECIDED_STATES:
            raise ConflictError(
                f"batch {batch.batch_number} is {batch.state.value}; "
                "a decided batch accepts no more data"
            )
        return batch

    async def record_import(
        self, actor: User, batch_id: int, summary: CsvImportSummary
    ) -> AuditEntry:
        """Append the ``CSV_IMPORTED`` audit entry for an import into ``batch_id``."""
        require_role(actor, Role.OPERATOR, Role.ADMIN)
        async with self._uow_factory() as uow:
            batch = found(await uow.batches.get(batch_id), f"batch {batch_id}")
            entry = await self._audit.append(
                uow,
                actor=actor,
                action=AuditAction.CSV_IMPORTED,
                entity_type=EntityType.BATCH,
                entity_id=batch.id,
                payload={"batch_number": batch.batch_number, **asdict(summary)},
            )
            await uow.commit()
        return entry
