"""Unit tests of the batch state machine, its role rules and the four-eyes principle."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from pressline.domain import batch as lifecycle
from pressline.domain.errors import (
    FourEyesViolationError,
    InvalidTransitionError,
    PermissionDeniedError,
    ReleaseBlockedError,
    ValidationError,
)
from pressline.domain.models import Batch, BatchState, Role, SignatureMeaning, User

T0 = datetime(2026, 3, 2, 8, 0, tzinfo=UTC)
REASON = "All IPC results within specification."


def user(user_id: int, role: Role, *, is_active: bool = True) -> User:
    return User(
        id=user_id,
        username=f"{role.value}{user_id}",
        full_name=f"Test {role.value}",
        role=role,
        is_active=is_active,
        created_at=T0,
    )


OPERATOR = user(1, Role.OPERATOR)
QA = user(2, Role.QA)
ADMIN = user(3, Role.ADMIN)


def planned_batch() -> Batch:
    return Batch(
        id=10,
        batch_number="B-2026-0001",
        product_id=1,
        machine_id=1,
        state=BatchState.PLANNED,
        planned_quantity=100_000,
        started_at=None,
        completed_at=None,
        decided_at=None,
        created_by=ADMIN.id,
        started_by=None,
        created_at=T0,
    )


def completed_batch(started_by: User = OPERATOR) -> Batch:
    running = lifecycle.start(planned_batch(), started_by, T0 + timedelta(hours=1))
    return lifecycle.complete(running, OPERATOR, T0 + timedelta(hours=9))


def release(batch: Batch, signer: User = QA, open_high_alarms: int = 0) -> Batch:
    return lifecycle.decide(
        batch,
        signer,
        SignatureMeaning.RELEASED,
        reason=REASON,
        open_high_alarms=open_high_alarms,
        now=T0 + timedelta(days=1),
    )


class TestHappyPath:
    def test_full_lifecycle_to_release(self) -> None:
        planned = planned_batch()
        running = lifecycle.start(planned, OPERATOR, T0 + timedelta(hours=1))
        completed = lifecycle.complete(running, OPERATOR, T0 + timedelta(hours=9))
        released = release(completed)

        assert planned.state is BatchState.PLANNED  # the input is never changed
        assert (running.state, running.started_at, running.started_by) == (
            BatchState.RUNNING,
            T0 + timedelta(hours=1),
            OPERATOR.id,
        )
        assert (completed.state, completed.completed_at) == (
            BatchState.COMPLETED,
            T0 + timedelta(hours=9),
        )
        assert (released.state, released.decided_at) == (
            BatchState.RELEASED,
            T0 + timedelta(days=1),
        )

    def test_reject(self) -> None:
        rejected = lifecycle.decide(
            completed_batch(),
            QA,
            SignatureMeaning.REJECTED,
            reason="Weight drift at end of batch.",
            open_high_alarms=0,
            now=T0 + timedelta(days=1),
        )
        assert rejected.state is BatchState.REJECTED
        assert rejected.decided_at == T0 + timedelta(days=1)


class TestRoles:
    @pytest.mark.parametrize("actor", [QA, ADMIN], ids=["qa", "admin"])
    def test_only_operator_starts(self, actor: User) -> None:
        with pytest.raises(PermissionDeniedError, match="only role operator may start"):
            lifecycle.start(planned_batch(), actor, T0)

    @pytest.mark.parametrize("actor", [QA, ADMIN], ids=["qa", "admin"])
    def test_only_operator_completes(self, actor: User) -> None:
        running = lifecycle.start(planned_batch(), OPERATOR, T0)
        with pytest.raises(PermissionDeniedError, match="only role operator may complete"):
            lifecycle.complete(running, actor, T0)

    @pytest.mark.parametrize("actor", [OPERATOR, ADMIN], ids=["operator", "admin"])
    def test_only_qa_decides(self, actor: User) -> None:
        with pytest.raises(PermissionDeniedError, match="only role qa may sign"):
            release(completed_batch(), signer=actor)

    def test_deactivated_user_cannot_act(self) -> None:
        with pytest.raises(PermissionDeniedError, match="deactivated"):
            lifecycle.start(planned_batch(), replace(OPERATOR, is_active=False), T0)


class TestTransitions:
    @pytest.mark.parametrize(
        "state", [BatchState.RUNNING, BatchState.COMPLETED, BatchState.RELEASED]
    )
    def test_start_needs_planned(self, state: BatchState) -> None:
        with pytest.raises(InvalidTransitionError, match=f"is {state.value}"):
            lifecycle.start(replace(planned_batch(), state=state), OPERATOR, T0)

    @pytest.mark.parametrize(
        "state", [BatchState.PLANNED, BatchState.COMPLETED, BatchState.REJECTED]
    )
    def test_complete_needs_running(self, state: BatchState) -> None:
        with pytest.raises(InvalidTransitionError, match="only a RUNNING batch"):
            lifecycle.complete(replace(planned_batch(), state=state), OPERATOR, T0)

    @pytest.mark.parametrize(
        "state",
        [BatchState.PLANNED, BatchState.RUNNING, BatchState.RELEASED, BatchState.REJECTED],
    )
    def test_decision_needs_completed(self, state: BatchState) -> None:
        with pytest.raises(InvalidTransitionError, match="only a COMPLETED batch"):
            release(replace(completed_batch(), state=state))

    def test_naive_time_is_rejected(self) -> None:
        with pytest.raises(ValidationError, match="timezone-aware"):
            lifecycle.start(planned_batch(), OPERATOR, datetime(2026, 3, 2, 8, 0))


class TestDecisionRules:
    def test_reviewed_is_not_a_decision(self) -> None:
        with pytest.raises(ValidationError, match="RELEASED or REJECTED"):
            lifecycle.decide(
                completed_batch(),
                QA,
                SignatureMeaning.REVIEWED,
                reason=REASON,
                open_high_alarms=0,
                now=T0,
            )

    @pytest.mark.parametrize("reason", ["", "too short", "   123456789   "])
    def test_reason_needs_ten_characters_after_stripping(self, reason: str) -> None:
        with pytest.raises(ValidationError, match="at least 10 characters"):
            lifecycle.decide(
                completed_batch(),
                QA,
                SignatureMeaning.REJECTED,
                reason=reason,
                open_high_alarms=0,
                now=T0,
            )

    def test_reason_of_exactly_ten_characters_is_accepted(self) -> None:
        decided = lifecycle.decide(
            completed_batch(),
            QA,
            SignatureMeaning.REJECTED,
            reason="  1234567890  ",
            open_high_alarms=0,
            now=T0,
        )
        assert decided.state is BatchState.REJECTED

    def test_batch_cannot_be_released_with_open_high_alarm(self) -> None:
        with pytest.raises(ReleaseBlockedError, match="1 open HIGH alarm"):
            release(completed_batch(), open_high_alarms=1)

    def test_batch_can_be_rejected_with_open_high_alarm(self) -> None:
        rejected = lifecycle.decide(
            completed_batch(),
            QA,
            SignatureMeaning.REJECTED,
            reason="Weight out of spec at station 7.",
            open_high_alarms=3,
            now=T0,
        )
        assert rejected.state is BatchState.REJECTED

    def test_four_eyes_same_user_cannot_start_and_release(self) -> None:
        # The operator who started the batch later holds the qa role (role change,
        # or an account with both duties). The domain still refuses the release.
        batch = completed_batch(started_by=OPERATOR)
        same_person_as_qa = replace(OPERATOR, role=Role.QA)

        with pytest.raises(FourEyesViolationError, match="a second person"):
            release(batch, signer=same_person_as_qa)

        assert release(batch, signer=QA).state is BatchState.RELEASED

    def test_four_eyes_does_not_prevent_rejection(self) -> None:
        batch = completed_batch(started_by=OPERATOR)
        rejected = lifecycle.decide(
            batch,
            replace(OPERATOR, role=Role.QA),
            SignatureMeaning.REJECTED,
            reason="Stopping this batch myself.",
            open_high_alarms=0,
            now=T0,
        )
        assert rejected.state is BatchState.REJECTED
