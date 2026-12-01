"""SignatureService: re-authentication, batch rules and atomic persistence (PRD 11.3)."""

from __future__ import annotations

from dataclasses import replace

import pytest
from tests.integration.services.service_helpers import (
    PASSWORDS,
    People,
    actions,
    audit_entries,
    raise_alarm,
)

from pressline.audit.service import AuditAction
from pressline.domain.errors import (
    AuthenticationError,
    FourEyesViolationError,
    InvalidTransitionError,
    PermissionDeniedError,
    ReleaseBlockedError,
    ValidationError,
)
from pressline.domain.models import Batch, BatchState, Machine, SignatureMeaning
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory
from pressline.ports.clock import FixedClock
from pressline.services import Services

REASON = "All in-process controls within specification."


async def _sign(
    services: Services,
    people: People,
    batch: Batch,
    *,
    meaning: SignatureMeaning = SignatureMeaning.RELEASED,
    username: str = "qa",
    password: str | None = None,
) -> object:
    return await services.signatures.sign_batch(
        session_user=people.qa,
        username=username,
        password=PASSWORDS[username] if password is None else password,
        batch_id=batch.id,
        meaning=meaning,
        reason=REASON,
    )


async def _state(services: Services, batch: Batch) -> BatchState:
    return (await services.batches.get(batch.id)).state


async def _signature_count(uow_factory: SqlAlchemyUnitOfWorkFactory, batch: Batch) -> int:
    async with uow_factory() as uow:
        return len(await uow.signatures.list_for_batch(batch.id))


async def test_signature_requires_reauthentication(
    services: Services,
    people: People,
    completed_batch: Batch,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
) -> None:
    with pytest.raises(AuthenticationError):
        await _sign(services, people, completed_batch, password="not-the-password")

    assert await _signature_count(uow_factory, completed_batch) == 0
    assert await _state(services, completed_batch) is BatchState.COMPLETED
    failed = (await audit_entries(uow_factory))[-1]
    assert failed.action == AuditAction.SIGNATURE_FAILED
    assert failed.actor_user_id == people.qa.id
    assert failed.payload["reason"] == "wrong_password"

    signature = await _sign(services, people, completed_batch)
    assert signature is not None
    assert await _state(services, completed_batch) is BatchState.RELEASED


async def test_release_persists_batch_signature_and_audit_entry_together(
    services: Services,
    people: People,
    completed_batch: Batch,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    clock: FixedClock,
) -> None:
    signature = await services.signatures.sign_batch(
        session_user=people.qa,
        username="qa",
        password=PASSWORDS["qa"],
        batch_id=completed_batch.id,
        meaning=SignatureMeaning.RELEASED,
        reason=f"  {REASON}  ",
    )

    entry = (await audit_entries(uow_factory))[-1]
    batch = await services.batches.get(completed_batch.id)
    assert batch.state is BatchState.RELEASED
    assert batch.decided_at == clock.now()
    assert signature.audit_log_id == entry.id
    assert signature.user_id == people.qa.id
    assert signature.reason == REASON
    assert signature.signed_at == entry.ts == clock.now()
    assert entry.action == AuditAction.BATCH_SIGNED
    assert entry.payload["meaning"] == "RELEASED"
    assert entry.payload["state_after"] == "RELEASED"
    assert (await services.audit.verify(uow_factory)).ok


async def test_credentials_of_another_user_are_rejected(
    services: Services,
    people: People,
    completed_batch: Batch,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
) -> None:
    with pytest.raises(AuthenticationError):
        await _sign(services, people, completed_batch, username="qa2")

    assert await _signature_count(uow_factory, completed_batch) == 0
    failed = (await audit_entries(uow_factory))[-1]
    assert failed.action == AuditAction.SIGNATURE_FAILED
    assert failed.payload["reason"] == "credentials_of_other_user"


async def test_operator_session_cannot_sign(
    services: Services,
    people: People,
    completed_batch: Batch,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
) -> None:
    before = await actions(uow_factory)
    with pytest.raises(PermissionDeniedError):
        await services.signatures.sign_batch(
            session_user=people.operator,
            username="operator",
            password=PASSWORDS["operator"],
            batch_id=completed_batch.id,
            meaning=SignatureMeaning.RELEASED,
            reason=REASON,
        )
    assert await actions(uow_factory) == before


async def test_release_blocked_by_open_high_alarm_at_service_level(
    services: Services,
    people: People,
    machine: Machine,
    completed_batch: Batch,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
) -> None:
    alarm_id = await raise_alarm(uow_factory, machine, completed_batch)

    with pytest.raises(ReleaseBlockedError):
        await _sign(services, people, completed_batch)
    assert await _signature_count(uow_factory, completed_batch) == 0
    assert await _state(services, completed_batch) is BatchState.COMPLETED

    await services.alarms.acknowledge(people.operator, alarm_id, "Checked, sample re-weighed.")
    await _sign(services, people, completed_batch)
    assert await _state(services, completed_batch) is BatchState.RELEASED


async def test_reject_is_allowed_with_open_high_alarm(
    services: Services,
    people: People,
    machine: Machine,
    completed_batch: Batch,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
) -> None:
    await raise_alarm(uow_factory, machine, completed_batch)

    signature = await _sign(services, people, completed_batch, meaning=SignatureMeaning.REJECTED)

    assert signature is not None
    assert await _state(services, completed_batch) is BatchState.REJECTED


async def test_four_eyes_same_user_cannot_start_and_release_at_service_level(
    services: Services,
    people: People,
    completed_batch: Batch,
    uow_factory: SqlAlchemyUnitOfWorkFactory,
) -> None:
    # The QA account is recorded as the one that started the batch (for example
    # an account whose role changed after starting it).
    async with uow_factory() as uow:
        await uow.batches.save(replace(completed_batch, started_by=people.qa.id))
        await uow.commit()

    with pytest.raises(FourEyesViolationError):
        await _sign(services, people, completed_batch)
    assert await _signature_count(uow_factory, completed_batch) == 0

    second_qa_session = replace(people, qa=people.qa2)
    await _sign(services, second_qa_session, completed_batch, username="qa2")
    assert await _state(services, completed_batch) is BatchState.RELEASED


async def test_only_completed_batches_can_be_signed(
    services: Services, people: People, running_batch: Batch
) -> None:
    with pytest.raises(InvalidTransitionError):
        await _sign(services, people, running_batch)


async def test_reason_must_be_long_enough(
    services: Services, people: People, completed_batch: Batch
) -> None:
    with pytest.raises(ValidationError):
        await services.signatures.sign_batch(
            session_user=people.qa,
            username="qa",
            password=PASSWORDS["qa"],
            batch_id=completed_batch.id,
            meaning=SignatureMeaning.RELEASED,
            reason="ok      ",
        )


async def test_batch_cannot_be_signed_twice(
    services: Services, people: People, completed_batch: Batch
) -> None:
    await _sign(services, people, completed_batch)
    with pytest.raises(InvalidTransitionError):
        await _sign(services, people, completed_batch, meaning=SignatureMeaning.REJECTED)
