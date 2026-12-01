"""Acknowledging an alarm: the dialog (HTMX) or page (fallback) with a mandatory comment.

HTMX flow: the "Acknowledge" button loads the dialog fragment into
``#dialog-host`` (``app.js`` opens it as a modal). Posting the form returns
an out-of-band notice (the dialog itself is replaced by nothing) and
``HX-Trigger: alarms-changed``, which makes the alarm lists and KPI tiles
reload. Validation errors re-render the dialog with the message.
"""

from __future__ import annotations

from http import HTTPStatus
from typing import Annotated, Final

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import Response

from pressline.api.deps import ServicesDep, require_roles
from pressline.domain.errors import ConflictError, ValidationError
from pressline.domain.models import Alarm, Role, User
from pressline.services.alarms import MAX_ACK_COMMENT_LENGTH, MIN_ACK_COMMENT_LENGTH
from pressline.web.rendering import (
    FlashLevel,
    flash,
    is_htmx,
    page_or_fragment,
    render,
    safe_next,
    see_other,
    sentence,
)

router = APIRouter()

Acknowledger = Annotated[User, Depends(require_roles(Role.OPERATOR, Role.QA))]
ALARMS_CHANGED_EVENT: Final = "alarms-changed"


def _dialog(
    request: Request,
    user: User,
    alarm: Alarm,
    *,
    next_url: str,
    comment: str = "",
    error: str | None = None,
    status_code: int = HTTPStatus.OK,
) -> Response:
    return page_or_fragment(
        request,
        page="acknowledge.html",
        fragment="partials/_ack_dialog.html",
        user=user,
        status_code=status_code,
        alarm=alarm,
        next_url=next_url,
        comment=comment,
        error=error,
        min_length=MIN_ACK_COMMENT_LENGTH,
        max_length=MAX_ACK_COMMENT_LENGTH,
    )


@router.get("/alarms/{alarm_id}/acknowledge")
async def acknowledge_form(
    *,
    request: Request,
    alarm_id: int,
    user: Acknowledger,
    services: ServicesDep,
    next_url: Annotated[str | None, Query(alias="next", max_length=500)] = None,
) -> Response:
    """The acknowledge dialog (fragment) or page."""
    alarm = await services.alarms.get(alarm_id)
    return _dialog(request, user, alarm, next_url=safe_next(next_url))


@router.post("/alarms/{alarm_id}/acknowledge")
async def acknowledge(
    *,
    request: Request,
    alarm_id: int,
    user: Acknowledger,
    services: ServicesDep,
    comment: Annotated[str, Form(max_length=2 * MAX_ACK_COMMENT_LENGTH)] = "",
    next_url: Annotated[str, Form(alias="next", max_length=500)] = "/",
) -> Response:
    """Acknowledge with a comment (operator or QA; the service checks again and audits)."""
    target = safe_next(next_url)
    try:
        alarm = await services.alarms.acknowledge(user, alarm_id, comment)
    except (ValidationError, ConflictError) as exc:
        current = await services.alarms.get(alarm_id)
        status = (
            HTTPStatus.CONFLICT
            if isinstance(exc, ConflictError)
            else HTTPStatus.UNPROCESSABLE_ENTITY
        )
        # HTMX swaps only successful responses into the dialog; the error is part of the form.
        return _dialog(
            request,
            user,
            current,
            next_url=target,
            comment=comment,
            error=sentence(str(exc)),
            status_code=HTTPStatus.OK if is_htmx(request) else status,
        )
    message = f"Alarm {alarm.code.value} acknowledged."
    if is_htmx(request):
        return render(
            request,
            "partials/_ack_done.html",
            user=user,
            message=message,
            headers={"HX-Trigger": ALARMS_CHANGED_EVENT},
        )
    flash(request, message, FlashLevel.SUCCESS)
    return see_other(target)
