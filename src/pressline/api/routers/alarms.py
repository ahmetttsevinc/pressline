"""``/api/v1/alarms``: list and acknowledge."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from pressline.api.deps import ServicesDep, current_user, require_roles
from pressline.api.schemas.records import AcknowledgeIn, AlarmOut
from pressline.domain.models import AlarmState, Role, User

router = APIRouter(prefix="/alarms", tags=["alarms"], dependencies=[Depends(current_user)])


@router.get("")
async def list_alarms(
    services: ServicesDep,
    state: AlarmState | None = None,
    batch_id: int | None = None,
    machine_id: int | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> list[AlarmOut]:
    """Alarms, newest first, optionally filtered."""
    alarms = await services.alarms.list(
        state=state, batch_id=batch_id, machine_id=machine_id, limit=limit
    )
    return [AlarmOut.model_validate(alarm) for alarm in alarms]


@router.post("/{alarm_id}/acknowledge")
async def acknowledge_alarm(
    alarm_id: int,
    body: AcknowledgeIn,
    user: Annotated[User, Depends(require_roles(Role.OPERATOR, Role.QA))],
    services: ServicesDep,
) -> AlarmOut:
    """Acknowledge an OPEN alarm with a comment (operator or QA)."""
    return AlarmOut.model_validate(await services.alarms.acknowledge(user, alarm_id, body.comment))
