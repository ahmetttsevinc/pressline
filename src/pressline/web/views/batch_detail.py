"""Batch detail page: header and state actions, SPC charts, capability, heatmap, alarms.

The signature form and the CSV import post to ``views.batch_records``; both
re-render parts of this page, so the page context is built in one place
(``detail_context``).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from pressline.api.deps import CurrentUser, ServicesDep, SettingsDep, require_roles
from pressline.config import Settings
from pressline.domain.errors import ConflictError, InvalidTransitionError
from pressline.domain.models import AlarmState, Batch, BatchState, Role, SignatureMeaning, User
from pressline.services import Services
from pressline.services.csv_imports import DECIDED_STATES
from pressline.web.presenters import capability_tiles, heatmap_rows, spc_chart_config, to_json
from pressline.web.rendering import FlashLevel, flash, render, see_other, sentence
from pressline.web.views.dashboard import can_acknowledge

router = APIRouter()

Operator = Annotated[User, Depends(require_roles(Role.OPERATOR))]
IMPORT_ROLES: Final = frozenset({Role.OPERATOR, Role.ADMIN})
SAMPLE_FILES: Final = (
    ("revolutions.csv", "Valid sample (all rows accepted)"),
    ("revolutions_with_error.csv", "Sample with one invalid row"),
)


def empty_sign_form(user: User) -> dict[str, str]:
    """Initial values of the signature form (the signer's own username)."""
    return {"username": user.username, "meaning": SignatureMeaning.RELEASED.value, "reason": ""}


async def detail_context(
    services: Services, settings: Settings, batch_id: int, user: User
) -> dict[str, Any]:
    """Everything the batch detail page renders, for ``user``."""
    detail = await services.batch_views.detail(batch_id)
    spc = await services.batch_views.spc_view(batch_id)
    turret_mean, heat_rows = heatmap_rows(spc.station_force_means)
    batch = detail.batch
    return {
        "detail": detail,
        "batch": batch,
        "spc": spc,
        "tiles": capability_tiles(spc.capability),
        "turret_mean": turret_mean,
        "heat_rows": heat_rows,
        "chart_config": to_json(
            spc_chart_config(
                spc.subgroups,
                spc.limits,
                spc.product,
                spc.baseline,
                display_timezone=settings.web.display_timezone,
            )
        ),
        "open_alarms": [a for a in detail.alarms if a.state is AlarmState.OPEN],
        "can_ack": can_acknowledge(user),
        "can_start": user.role is Role.OPERATOR and batch.state is BatchState.PLANNED,
        "can_complete": user.role is Role.OPERATOR and batch.state is BatchState.RUNNING,
        "can_sign": user.role is Role.QA and batch.state is BatchState.COMPLETED,
        "can_import": user.role in IMPORT_ROLES and batch.state not in DECIDED_STATES,
        "sign_form": empty_sign_form(user),
        "sign_error": None,
        "csv_outcome": None,
        "csv_error": None,
        "csv_rejected_by_pipeline": [],
        "csv_counts": {},
        "sample_files": SAMPLE_FILES,
        "max_upload_mb": settings.web.max_upload_bytes // (1024 * 1024),
    }


@router.get("/batches/{batch_id}")
async def batch_page(
    request: Request,
    batch_id: int,
    user: CurrentUser,
    services: ServicesDep,
    settings: SettingsDep,
) -> Response:
    """The batch detail page."""
    context = await detail_context(services, settings, batch_id, user)
    return render(request, "batch_detail.html", user=user, **context)


@router.get("/batches/{batch_id}/partials/alarms")
async def batch_alarms(
    request: Request, batch_id: int, user: CurrentUser, services: ServicesDep
) -> Response:
    """The alarm history of the batch (reloaded after an acknowledgement)."""
    detail = await services.batch_views.detail(batch_id)
    return render(
        request,
        "partials/_batch_alarms.html",
        user=user,
        detail=detail,
        batch=detail.batch,
        can_ack=can_acknowledge(user),
    )


Transition = Callable[[User, int], Awaitable[Batch]]


async def _transition(
    request: Request, user: User, batch_id: int, action: Transition, verb: str
) -> Response:
    try:
        batch = await action(user, batch_id)
    except (InvalidTransitionError, ConflictError) as exc:
        flash(request, f"Could not {verb} the batch: {sentence(str(exc))}", FlashLevel.ERROR)
    else:
        flash(request, f"Batch {batch.batch_number} is now {batch.state.value}.")
    return see_other(f"/batches/{batch_id}")


@router.post("/batches/{batch_id}/start")
async def start_batch(
    request: Request, batch_id: int, user: Operator, services: ServicesDep
) -> Response:
    """Start a PLANNED batch (operator), then back to the page (Post/Redirect/Get)."""
    return await _transition(request, user, batch_id, services.batches.start, "start")


@router.post("/batches/{batch_id}/complete")
async def complete_batch(
    request: Request, batch_id: int, user: Operator, services: ServicesDep
) -> Response:
    """Complete a RUNNING batch (operator)."""
    return await _transition(request, user, batch_id, services.batches.complete, "complete")
