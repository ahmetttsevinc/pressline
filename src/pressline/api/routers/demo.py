"""``/api/v1/demo``: the demo control panel's proxy to the simulator (demo mode only).

Every route answers 404 unless ``demo_mode`` is on. Reading needs a login;
changing the simulated press needs role operator, qa or admin, a CSRF token
and is rate limited per client IP. The allowlist lives in ``api.demo``.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, status

from pressline.api.demo import ALLOWED_FAULT_TYPES, SimulatorState, parse_demo_fault
from pressline.api.deps import AppStateDep, current_user, require_demo_mode, require_roles
from pressline.api.ratelimit import RateLimit, rate_limit
from pressline.api.schemas.ops import (
    DemoFaultCreatedOut,
    DemoFaultsClearedOut,
    DemoSpeedIn,
    DemoStateOut,
)
from pressline.domain.models import Role
from pressline.logging import get_logger

_log = get_logger(__name__)

router = APIRouter(
    prefix="/demo",
    tags=["demo"],
    dependencies=[Depends(require_demo_mode), Depends(current_user)],
)
_change_press = [
    Depends(require_roles(Role.OPERATOR, Role.QA, Role.ADMIN)),
    Depends(rate_limit(RateLimit.DEMO_FAULTS)),
]

FAULT_EXAMPLE = {"type": "punch_wear", "params": {"station": 7}}


@router.get("/state")
async def demo_state(state: AppStateDep) -> DemoStateOut:
    """The simulated press: machine state, speed, revolution counter, active faults."""
    return _state_out(await state.simulator.state())


@router.post("/faults", status_code=status.HTTP_201_CREATED, dependencies=_change_press)
async def inject_fault(
    state: AppStateDep,
    body: Annotated[
        Any,
        Body(
            description=f"one of {', '.join(ALLOWED_FAULT_TYPES)} with bounded params",
            examples=[FAULT_EXAMPLE],
        ),
    ],
) -> DemoFaultCreatedOut:
    """Inject an allowlisted fault; anything outside the allowlist is answered with 400."""
    fault = parse_demo_fault(body, station_count=state.settings.simulator.stations)
    fault_id = await state.simulator.add_fault(fault)
    _log.info("demo_fault_injected", fault_type=fault.type, fault_id=fault_id)
    return DemoFaultCreatedOut(fault_id=fault_id)


@router.delete("/faults", dependencies=_change_press)
async def clear_faults(state: AppStateDep) -> DemoFaultsClearedOut:
    """Remove every active fault."""
    return DemoFaultsClearedOut(removed=await state.simulator.clear_faults())


@router.put("/speed", dependencies=_change_press)
async def set_speed(body: DemoSpeedIn, state: AppStateDep) -> DemoStateOut:
    """Set the turret speed (10 to 100 rpm, else 400)."""
    return _state_out(await state.simulator.set_speed(body.rpm))


def _state_out(simulator: SimulatorState) -> DemoStateOut:
    return DemoStateOut.model_validate(simulator.model_dump())
