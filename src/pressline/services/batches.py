"""Batch lifecycle use cases: create, start, complete; plain reads.

Signing (release / reject) lives in ``auth.signatures`` because it needs
re-authentication; read models for the batch detail page are in
``services.batch_views``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from datetime import date, datetime
from typing import Final

from pressline.audit.service import AuditAction, AuditService, EntityType
from pressline.auth.service import require_role
from pressline.domain import batch as batch_rules
from pressline.domain.errors import ValidationError
from pressline.domain.models import Batch, BatchState, Role, User
from pressline.ports.clock import Clock
from pressline.ports.repositories import UnitOfWorkFactory
from pressline.services._common import found

MAX_PLANNED_QUANTITY: Final = 100_000_000
_BATCH_NUMBER_PATTERN: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{2,39}")


def validate_batch_number(batch_number: str) -> str:
    """Return the stripped batch number or raise ``ValidationError``.

    3 to 40 characters: letters, digits, ``.``, ``_``, ``/`` and ``-``,
    starting with a letter or digit.
    """
    stripped = batch_number.strip()
    if not _BATCH_NUMBER_PATTERN.fullmatch(stripped):
        raise ValidationError(
            "batch number must be 3 to 40 characters of letters, digits, '.', '_', '/' or '-'"
        )
    return stripped


def format_batch_number(product_code: str, day: date, sequence: int) -> str:
    """Return a date based batch number, e.g. ``PARA-500-20261130-01``."""
    return f"{product_code}-{day:%Y%m%d}-{sequence:02d}"


Transition = Callable[[Batch, User, datetime], Batch]


class BatchService:
    """Create, start and complete batches; list and read them."""

    def __init__(self, uow_factory: UnitOfWorkFactory, clock: Clock, audit: AuditService) -> None:
        self._uow_factory = uow_factory
        self._clock = clock
        self._audit = audit

    async def create(
        self,
        actor: User,
        *,
        batch_number: str,
        product_id: int,
        machine_id: int,
        planned_quantity: int,
    ) -> Batch:
        """Plan a batch (operator or admin). It starts in state PLANNED.

        Raises ``ValidationError``, ``NotFoundError`` (product or machine) or
        ``ConflictError`` (duplicate batch number).
        """
        require_role(actor, Role.OPERATOR, Role.ADMIN)
        batch_number = validate_batch_number(batch_number)
        if not 0 < planned_quantity <= MAX_PLANNED_QUANTITY:
            raise ValidationError(
                f"planned quantity must be between 1 and {MAX_PLANNED_QUANTITY}, "
                f"got {planned_quantity}"
            )
        now = self._clock.now()
        async with self._uow_factory() as uow:
            product = found(await uow.products.get(product_id), f"product {product_id}")
            machine = found(await uow.machines.get(machine_id), f"machine {machine_id}")
            batch = await uow.batches.add(
                batch_number=batch_number,
                product_id=product.id,
                machine_id=machine.id,
                planned_quantity=planned_quantity,
                created_by=actor.id,
                created_at=now,
            )
            await self._audit.append(
                uow,
                actor=actor,
                action=AuditAction.BATCH_CREATED,
                entity_type=EntityType.BATCH,
                entity_id=batch.id,
                payload={
                    "batch_number": batch.batch_number,
                    "product_code": product.code,
                    "machine_code": machine.code,
                    "planned_quantity": planned_quantity,
                },
                at=now,
            )
            await uow.commit()
        return batch

    async def start(self, actor: User, batch_id: int) -> Batch:
        """Start a PLANNED batch (operator). New revolutions of the machine are assigned to it.

        Raises ``PermissionDeniedError``, ``NotFoundError``,
        ``InvalidTransitionError`` or ``ConflictError`` (the machine already
        has a RUNNING batch).
        """
        return await self._transition(actor, batch_id, batch_rules.start, AuditAction.BATCH_STARTED)

    async def complete(self, actor: User, batch_id: int) -> Batch:
        """Complete a RUNNING batch (operator); it then awaits the QA decision."""
        return await self._transition(
            actor, batch_id, batch_rules.complete, AuditAction.BATCH_COMPLETED
        )

    async def get(self, batch_id: int) -> Batch:
        """Return one batch or raise ``NotFoundError``."""
        async with self._uow_factory() as uow:
            return found(await uow.batches.get(batch_id), f"batch {batch_id}")

    async def list(
        self,
        *,
        state: BatchState | None = None,
        machine_id: int | None = None,
        limit: int = 200,
    ) -> Sequence[Batch]:
        """Return batches, newest first, optionally filtered by state and machine."""
        async with self._uow_factory() as uow:
            return await uow.batches.list(state=state, machine_id=machine_id, limit=limit)

    async def _transition(
        self, actor: User, batch_id: int, transition: Transition, action: AuditAction
    ) -> Batch:
        now = self._clock.now()
        async with self._uow_factory() as uow:
            batch = found(await uow.batches.get(batch_id, for_update=True), f"batch {batch_id}")
            saved = await uow.batches.save(transition(batch, actor, now))
            await self._audit.append(
                uow,
                actor=actor,
                action=action,
                entity_type=EntityType.BATCH,
                entity_id=saved.id,
                payload={
                    "batch_number": saved.batch_number,
                    "state_before": batch.state.value,
                    "state_after": saved.state.value,
                },
                at=now,
            )
            await uow.commit()
        return saved
