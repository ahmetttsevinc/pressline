"""Electronic signatures on batch decisions (PRD 11.3).

A signature binds a person, a meaning (RELEASED / REJECTED) and a reason to a
batch at one instant. Inspired by 21 CFR Part 11 principles, signing needs:

1. a logged-in QA session,
2. both signature components (username *and* password) entered again at the
   moment of signing, belonging to the logged-in user,
3. the batch rules of ``domain.batch.decide`` (COMPLETED, reason length,
   four-eyes, no open HIGH alarms on release).

The batch state change, the audit entry and the signature row (which points
at that audit entry) are written in one transaction. A failed
re-authentication writes nothing but a ``SIGNATURE_FAILED`` audit entry.
"""

from __future__ import annotations

from pressline.audit.service import AuditAction, AuditService, EntityType
from pressline.auth.service import (
    INVALID_CREDENTIALS,
    MAX_USERNAME_LENGTH,
    CredentialCheck,
    require_role,
)
from pressline.domain import batch as batch_rules
from pressline.domain.errors import AuthenticationError, NotFoundError
from pressline.domain.models import Role, Signature, SignatureMeaning, User
from pressline.ports.clock import Clock
from pressline.ports.repositories import UnitOfWork, UnitOfWorkFactory

SESSION_MISMATCH_FAILURE = "credentials_of_other_user"
"""Audit reason when the re-entered credentials belong to someone else than the session."""


class SignatureService:
    """Signs batch decisions."""

    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        clock: Clock,
        audit: AuditService,
        credentials: CredentialCheck,
    ) -> None:
        self._uow_factory = uow_factory
        self._clock = clock
        self._audit = audit
        self._credentials = credentials

    async def sign_batch(
        self,
        *,
        session_user: User,
        username: str,
        password: str,
        batch_id: int,
        meaning: SignatureMeaning,
        reason: str,
    ) -> Signature:
        """Release or reject a COMPLETED batch with an electronic signature.

        Raises ``PermissionDeniedError`` (session user is not QA),
        ``AuthenticationError`` (wrong components, or components of another
        user than the session user; audited as ``SIGNATURE_FAILED``),
        ``NotFoundError`` and the domain errors of ``domain.batch.decide``.
        """
        require_role(session_user, Role.QA)
        async with self._uow_factory() as uow:
            result = await self._credentials.check(uow, username, password)
            signer = result.verified_user
            if signer is None or signer.id != session_user.id:
                failure = (
                    result.failure.value if result.failure is not None else SESSION_MISMATCH_FAILURE
                )
                await self._audit.append(
                    uow,
                    actor=session_user,
                    action=AuditAction.SIGNATURE_FAILED,
                    entity_type=EntityType.BATCH,
                    entity_id=batch_id,
                    payload={
                        "attempted_username": username[:MAX_USERNAME_LENGTH],
                        "meaning": meaning.value,
                        "reason": failure,
                    },
                )
                await uow.commit()
                raise AuthenticationError(INVALID_CREDENTIALS)
            signature = await self._decide(uow, signer, batch_id, meaning, reason.strip())
            await uow.commit()
        return signature

    async def _decide(
        self,
        uow: UnitOfWork,
        signer: User,
        batch_id: int,
        meaning: SignatureMeaning,
        reason: str,
    ) -> Signature:
        batch = await uow.batches.get(batch_id, for_update=True)
        if batch is None:
            raise NotFoundError(f"batch {batch_id} does not exist")
        now = self._clock.now()
        decided = batch_rules.decide(
            batch,
            signer,
            meaning,
            reason=reason,
            open_high_alarms=await uow.alarms.count_open_high(batch.id),
            now=now,
        )
        saved = await uow.batches.save(decided)
        entry = await self._audit.append(
            uow,
            actor=signer,
            action=AuditAction.BATCH_SIGNED,
            entity_type=EntityType.BATCH,
            entity_id=saved.id,
            payload={
                "batch_number": saved.batch_number,
                "meaning": meaning.value,
                "reason": reason,
                "signer_full_name": signer.full_name,
                "state_before": batch.state.value,
                "state_after": saved.state.value,
            },
            at=now,
        )
        return await uow.signatures.add(
            user_id=signer.id,
            batch_id=saved.id,
            meaning=meaning,
            reason=reason,
            signed_at=now,
            audit_log_id=entry.id,
        )
