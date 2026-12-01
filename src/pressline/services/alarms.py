"""Alarm use cases: list and acknowledge (PRD 9.2 lifecycle ``OPEN -> ACKNOWLEDGED``)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from pressline.audit.service import AuditAction, AuditService, EntityType
from pressline.auth.service import require_role
from pressline.domain.models import Alarm, AlarmState, Role, User
from pressline.ports.clock import Clock
from pressline.ports.repositories import UnitOfWorkFactory
from pressline.services._common import clean_text, found

MIN_ACK_COMMENT_LENGTH: Final = 3
MAX_ACK_COMMENT_LENGTH: Final = 500


class AlarmService:
    """Lists alarms and acknowledges them with a mandatory comment."""

    def __init__(self, uow_factory: UnitOfWorkFactory, clock: Clock, audit: AuditService) -> None:
        self._uow_factory = uow_factory
        self._clock = clock
        self._audit = audit

    async def list(
        self,
        *,
        state: AlarmState | None = None,
        batch_id: int | None = None,
        machine_id: int | None = None,
        limit: int = 200,
    ) -> Sequence[Alarm]:
        """Return alarms, newest first, optionally filtered."""
        async with self._uow_factory() as uow:
            return await uow.alarms.list(
                state=state, batch_id=batch_id, machine_id=machine_id, limit=limit
            )

    async def get(self, alarm_id: int) -> Alarm:
        """Return one alarm or raise ``NotFoundError``."""
        async with self._uow_factory() as uow:
            return found(await uow.alarms.get(alarm_id), f"alarm {alarm_id}")

    async def acknowledge(self, actor: User, alarm_id: int, comment: str) -> Alarm:
        """Acknowledge an OPEN alarm (operator or QA) with a comment of at least 3 characters.

        Acknowledged alarms stay visible in the batch history and no longer
        block release. Raises ``PermissionDeniedError``, ``ValidationError``,
        ``NotFoundError`` or ``ConflictError`` (already acknowledged).
        """
        require_role(actor, Role.OPERATOR, Role.QA)
        comment = clean_text(
            comment,
            "acknowledgement comment",
            min_length=MIN_ACK_COMMENT_LENGTH,
            max_length=MAX_ACK_COMMENT_LENGTH,
        )
        now = self._clock.now()
        async with self._uow_factory() as uow:
            alarm = await uow.alarms.acknowledge(
                alarm_id, user_id=actor.id, at=now, comment=comment
            )
            await self._audit.append(
                uow,
                actor=actor,
                action=AuditAction.ALARM_ACKNOWLEDGED,
                entity_type=EntityType.ALARM,
                entity_id=alarm.id,
                payload={
                    "code": alarm.code.value,
                    "severity": alarm.severity.value,
                    "station": alarm.station,
                    "batch_id": alarm.batch_id,
                    "machine_id": alarm.machine_id,
                    "comment": comment,
                },
                at=now,
            )
            await uow.commit()
        return alarm
