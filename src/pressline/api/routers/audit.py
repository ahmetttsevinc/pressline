"""``/api/v1/audit``: browse the trail and verify the hash chain (QA, admin)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from pressline.api.deps import ServicesDep, require_roles
from pressline.api.schemas.common import Page, decode_cursor, encode_cursor
from pressline.api.schemas.records import AuditEntryOut, VerificationOut
from pressline.domain.errors import ValidationError
from pressline.domain.models import Role, User

router = APIRouter(prefix="/audit", tags=["audit"])
Reviewer = Annotated[User, Depends(require_roles(Role.QA, Role.ADMIN))]


@router.get("")
async def list_audit_entries(
    *,
    user: Reviewer,
    services: ServicesDep,
    entity_type: Annotated[str | None, Query(max_length=40)] = None,
    entity_id: Annotated[str | None, Query(max_length=100)] = None,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> Page[AuditEntryOut]:
    """Entries newest first, optionally for one entity; follow ``next_cursor`` for older ones."""
    page = await services.audit_trail.list_entries(
        user,
        entity_type=entity_type,
        entity_id=entity_id,
        before_id=_before_id(cursor),
        limit=limit,
    )
    return Page[AuditEntryOut](
        items=[AuditEntryOut.model_validate(entry) for entry in page.entries],
        next_cursor=encode_cursor([page.next_before_id]) if page.next_before_id else None,
    )


@router.get("/verify")
async def verify_audit_chain(user: Reviewer, services: ServicesDep) -> VerificationOut:
    """Recompute the whole hash chain and report the first broken entry, if any."""
    return VerificationOut.of(await services.audit_trail.verify(user))


def _before_id(cursor: str | None) -> int | None:
    if cursor is None:
        return None
    match decode_cursor(cursor):
        case [int(before_id)] if before_id > 0:
            return before_id
    raise ValidationError("cursor is malformed; pass back a next_cursor unchanged")
