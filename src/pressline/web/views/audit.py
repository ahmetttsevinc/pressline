"""Audit trail (QA, admin): filterable, keyset-paged table and the chain verification."""

from __future__ import annotations

import json
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response

from pressline.api.deps import ServicesDep, require_roles
from pressline.audit.service import EntityType
from pressline.domain.models import AuditEntry, Role, User
from pressline.web.rendering import is_htmx, render

router = APIRouter()

Reviewer = Annotated[User, Depends(require_roles(Role.QA, Role.ADMIN))]
PAGE_SIZE: Final = 50
SUMMARY_LENGTH: Final = 90
SHORT_HASH: Final = 12


def payload_summary(payload: dict[str, Any]) -> str:
    """One line of compact JSON, shortened for the table cell."""
    compact = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(", ", ": "))
    return compact if len(compact) <= SUMMARY_LENGTH else compact[: SUMMARY_LENGTH - 3] + "..."


def payload_pretty(payload: dict[str, Any]) -> str:
    """Indented JSON for the expanded view."""
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, indent=2)


def _rows(entries: tuple[AuditEntry, ...]) -> list[dict[str, Any]]:
    return [
        {
            "entry": entry,
            "summary": payload_summary(entry.payload),
            "pretty": payload_pretty(entry.payload),
            "short_hash": entry.hash[:SHORT_HASH],
        }
        for entry in entries
    ]


@router.get("/audit")
async def audit_trail(
    *,
    request: Request,
    user: Reviewer,
    services: ServicesDep,
    entity_type: Annotated[str, Query(max_length=40)] = "",
    entity_id: Annotated[str, Query(max_length=100)] = "",
    before: Annotated[int | None, Query(ge=1)] = None,
) -> Response:
    """Entries newest first; ``before`` pages to older entries (keyset)."""
    page = await services.audit_trail.list_entries(
        user,
        entity_type=entity_type.strip() or None,
        entity_id=entity_id.strip() or None,
        before_id=before,
        limit=PAGE_SIZE,
    )
    return render(
        request,
        "audit.html",
        user=user,
        rows=_rows(page.entries),
        next_before=page.next_before_id,
        entity_type=entity_type.strip(),
        entity_id=entity_id.strip(),
        entity_types=[kind.value for kind in EntityType],
        paged=before is not None,
        verification=None,
    )


@router.get("/audit/verify")
async def verify_chain(request: Request, user: Reviewer, services: ServicesDep) -> Response:
    """Recompute the hash chain; HTMX gets the banner, a plain request the page with it."""
    verification = await services.audit_trail.verify(user)
    if is_htmx(request):
        return render(request, "partials/_verify_banner.html", user=user, verification=verification)
    page = await services.audit_trail.list_entries(user, limit=PAGE_SIZE)
    return render(
        request,
        "audit.html",
        user=user,
        rows=_rows(page.entries),
        next_before=page.next_before_id,
        entity_type="",
        entity_id="",
        entity_types=[kind.value for kind in EntityType],
        paged=False,
        verification=verification,
    )
