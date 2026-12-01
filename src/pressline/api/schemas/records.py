"""Alarms and audit trail entries."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import Field

from pressline.api.schemas.common import ApiModel, InputModel
from pressline.audit.chain import VerificationResult
from pressline.domain.models import AlarmCode, AlarmState, Severity


class AlarmOut(ApiModel):
    """An alarm with its lifecycle state."""

    id: int
    batch_id: int | None
    machine_id: int
    code: AlarmCode
    severity: Severity
    station: int | None
    message: str
    details: dict[str, Any]
    raised_at: datetime
    state: AlarmState
    acknowledged_by: int | None
    acknowledged_at: datetime | None
    ack_comment: str | None


class AcknowledgeIn(InputModel):
    """The mandatory acknowledgement comment (length rules are enforced by the service)."""

    comment: str = Field(max_length=2000)


class AuditEntryOut(ApiModel):
    """One link of the hash-chained audit trail."""

    id: int
    ts: datetime
    actor_user_id: int | None
    actor_label: str
    action: str
    entity_type: str
    entity_id: str
    payload: dict[str, Any]
    prev_hash: str
    hash: str


class VerificationOut(ApiModel):
    """Result of verifying the whole chain; ``first_broken_id`` names the first bad entry."""

    ok: bool
    checked: int
    first_broken_id: int | None
    reason: str | None

    @classmethod
    def of(cls, result: VerificationResult) -> VerificationOut:
        """Build from the chain verification result."""
        return cls(
            ok=result.ok,
            checked=result.checked,
            first_broken_id=result.first_broken_id,
            reason=result.reason,
        )
