"""Batch lifecycle as a pure state machine.

``PLANNED -> RUNNING -> COMPLETED -> RELEASED | REJECTED``; nothing else.

Every transition is a function that checks who acts and in which state the
batch is, then returns a *new* ``Batch`` (the input is never mutated). The
caller persists the result and writes the audit entry. Rules enforced here:

- start and complete: role ``operator`` only (admins plan batches but do not
  run the machine),
- decisions (release / reject): role ``qa``, batch ``COMPLETED``, a reason of
  at least ``MIN_REASON_LENGTH`` characters,
- release is blocked while HIGH alarms are open; reject is always possible,
- four-eyes: whoever started the batch can never release it, whatever roles
  that account holds now.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

from pressline.domain.errors import (
    FourEyesViolationError,
    InvalidTransitionError,
    PermissionDeniedError,
    ReleaseBlockedError,
    ValidationError,
)
from pressline.domain.models import Batch, BatchState, Role, SignatureMeaning, User

MIN_REASON_LENGTH = 10
"""Minimum length of a signature reason after stripping surrounding whitespace."""

_DECISIONS: dict[SignatureMeaning, BatchState] = {
    SignatureMeaning.RELEASED: BatchState.RELEASED,
    SignatureMeaning.REJECTED: BatchState.REJECTED,
}


def start(batch: Batch, user: User, now: datetime) -> Batch:
    """Start a PLANNED batch: it becomes RUNNING and records who started it and when."""
    _require_role(user, Role.OPERATOR, "start a batch")
    _require_state(batch, BatchState.PLANNED, "started")
    _require_aware(now)
    return replace(batch, state=BatchState.RUNNING, started_at=now, started_by=user.id)


def complete(batch: Batch, user: User, now: datetime) -> Batch:
    """Complete a RUNNING batch: production is over, the batch awaits a QA decision."""
    _require_role(user, Role.OPERATOR, "complete a batch")
    _require_state(batch, BatchState.RUNNING, "completed")
    _require_aware(now)
    return replace(batch, state=BatchState.COMPLETED, completed_at=now)


def decide(
    batch: Batch,
    signer: User,
    meaning: SignatureMeaning,
    *,
    reason: str,
    open_high_alarms: int,
    now: datetime,
) -> Batch:
    """Release or reject a COMPLETED batch on behalf of a QA signer.

    Raises ``PermissionDeniedError`` (not QA), ``ValidationError`` (meaning is
    not a decision, reason too short), ``InvalidTransitionError`` (batch not
    COMPLETED), ``FourEyesViolationError`` (signer started the batch and wants
    to release it) or ``ReleaseBlockedError`` (open HIGH alarms on release).
    """
    _require_role(signer, Role.QA, "sign a batch decision")
    target_state = _DECISIONS.get(meaning)
    if target_state is None:
        raise ValidationError(f"a batch decision must be RELEASED or REJECTED, got {meaning}")
    if len(reason.strip()) < MIN_REASON_LENGTH:
        raise ValidationError(f"the reason must be at least {MIN_REASON_LENGTH} characters long")
    _require_state(batch, BatchState.COMPLETED, meaning.value.lower())
    _require_aware(now)
    if target_state == BatchState.RELEASED:
        if batch.started_by is not None and signer.id == batch.started_by:
            raise FourEyesViolationError(
                f"batch {batch.batch_number} was started by the same user; "
                "a second person has to release it"
            )
        if open_high_alarms > 0:
            raise ReleaseBlockedError(
                f"batch {batch.batch_number} has {open_high_alarms} open HIGH alarm(s); "
                "acknowledge them before release"
            )
    return replace(batch, state=target_state, decided_at=now)


def _require_role(user: User, role: Role, action: str) -> None:
    if not user.is_active:
        raise PermissionDeniedError(f"user {user.username} is deactivated")
    if user.role != role:
        raise PermissionDeniedError(f"only role {role.value} may {action}, not {user.role.value}")


def _require_state(batch: Batch, expected: BatchState, verb: str) -> None:
    if batch.state != expected:
        raise InvalidTransitionError(
            f"batch {batch.batch_number} is {batch.state.value}; "
            f"only a {expected.value} batch can be {verb}"
        )


def _require_aware(now: datetime) -> None:
    if now.utcoffset() is None:
        raise ValidationError("transition time must be timezone-aware")
