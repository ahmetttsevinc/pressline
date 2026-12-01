"""The demo control panel on the dashboard (demo mode only).

Each button posts one of the fixed ``PRESETS``; the request body built from
it still goes through the API's allowlist (``api.demo.parse_demo_fault``), so
the panel cannot send anything the JSON API would refuse. Rate limiting and
an unreachable simulator are reported inside the panel.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import Response

from pressline.api.demo import (
    MAX_DEMO_RPM,
    MIN_DEMO_RPM,
    SimulatorBadGatewayError,
    SimulatorState,
    SimulatorUnavailableError,
    parse_demo_fault,
)
from pressline.api.deps import AppStateDep, CurrentUser, require_demo_mode, require_roles
from pressline.api.ratelimit import RateLimit
from pressline.domain.models import Role, User
from pressline.logging import get_logger
from pressline.web.limits import RateLimitNotice, soft_rate_limit
from pressline.web.rendering import FlashLevel, flash, is_htmx, render, see_other

_log = get_logger(__name__)

router = APIRouter(dependencies=[Depends(require_demo_mode)])

PressChanger = Annotated[User, Depends(require_roles(Role.OPERATOR, Role.QA, Role.ADMIN))]
DemoLimit = Annotated[RateLimitNotice, Depends(soft_rate_limit(RateLimit.DEMO_FAULTS))]
UNREACHABLE: Final = (
    "The simulator cannot be reached right now. The dashboard keeps showing the data "
    "that arrives; try the panel again in a moment."
)


@dataclass(frozen=True, slots=True)
class FaultPreset:
    """A demo panel button: the fault it injects and what the visitor should expect."""

    key: str
    label: str
    expectation: str
    body: dict[str, Any]


PRESETS: Final = (
    FaultPreset(
        "punch_wear",
        "Simulate punch wear (station 7)",
        "Main force of station 7 drops 0.2 kN per revolution. Expect a STATION_DEVIATION "
        "alarm for station 7 after about 10 revolutions (about 20 s at 30 rpm).",
        {"type": "punch_wear", "params": {"station": 7}},
    ),
    FaultPreset(
        "fill_drift",
        "Simulate fill drift",
        "Fill weight rises 1 mg per revolution on every station. Expect SPC rule alarms "
        "within about 10 revolutions, WEIGHT_OUT_OF_SPEC (HIGH) after about 25.",
        {"type": "fill_drift", "params": {"rate_mg_per_rev": 1.0}},
    ),
    FaultPreset(
        "sticking",
        "Simulate sticking (station 12)",
        "Ejection force of station 12 rises 10 N per revolution. Expect EJECTION_HIGH "
        "after about 25 revolutions; the press trips to FAULT after about 65.",
        {"type": "sticking", "params": {"station": 12}},
    ),
    FaultPreset(
        "noise_burst",
        "Noise burst",
        "Measurement noise is four times higher for 20 revolutions. Expect SPC_RULE_1 "
        "within a few revolutions, possibly WEIGHT_OUT_OF_SPEC.",
        {"type": "noise_burst", "params": {"duration_revs": 20, "factor": 4.0}},
    ),
    FaultPreset(
        "data_gap",
        "Data gap",
        "The next 5 revolutions are not published. Expect a DATA_GAP alarm (LOW) as soon "
        "as data resumes, about 10 s at 30 rpm.",
        {"type": "data_gap", "params": {"revs": 5}},
    ),
)
PRESETS_BY_KEY: Final = {preset.key: preset for preset in PRESETS}


def _status(
    request: Request,
    user: User,
    *,
    simulator: SimulatorState | None,
    message: str | None = None,
    level: FlashLevel = FlashLevel.SUCCESS,
) -> Response:
    if not is_htmx(request):
        if message is not None:
            flash(request, message, level)
        return see_other("/")
    return render(
        request,
        "partials/_demo_status.html",
        user=user,
        simulator=simulator,
        message=message,
        level=level.value,
    )


async def _current_state(state: AppStateDep) -> SimulatorState | None:
    try:
        return await state.simulator.state()
    except (SimulatorUnavailableError, SimulatorBadGatewayError):
        return None


async def _refused(request: Request, user: User, state: AppStateDep, message: str) -> Response:
    return _status(
        request,
        user,
        simulator=await _current_state(state),
        message=message,
        level=FlashLevel.ERROR,
    )


@router.get("/partials/demo")
async def demo_status(request: Request, user: CurrentUser, state: AppStateDep) -> Response:
    """Machine state and active faults of the simulated press (polled by the panel)."""
    return render(
        request,
        "partials/_demo_state.html",
        user=user,
        simulator=await _current_state(state),
        oob=False,
    )


@router.post("/demo/faults")
async def inject_fault(
    request: Request,
    user: PressChanger,
    state: AppStateDep,
    limited: DemoLimit,
    fault: Annotated[str, Form(max_length=40)] = "",
) -> Response:
    """Inject one of the preset faults."""
    if limited is not None:
        return await _refused(request, user, state, limited)
    preset = PRESETS_BY_KEY.get(fault)
    if preset is None:
        return await _refused(
            request, user, state, "Unknown fault. Use one of the buttons of the panel."
        )
    parsed = parse_demo_fault(preset.body, station_count=state.settings.simulator.stations)
    try:
        await state.simulator.add_fault(parsed)
    except (SimulatorUnavailableError, SimulatorBadGatewayError):
        return _status(request, user, simulator=None, message=UNREACHABLE, level=FlashLevel.ERROR)
    _log.info("demo_fault_injected", fault_type=parsed.type, by=user.username)
    return _status(
        request,
        user,
        simulator=await _current_state(state),
        message=f"{preset.label}: injected. {preset.expectation}",
    )


@router.post("/demo/faults/clear")
async def clear_faults(
    request: Request, user: PressChanger, state: AppStateDep, limited: DemoLimit
) -> Response:
    """Remove every active fault (and reset a FAULT trip)."""
    if limited is not None:
        return await _refused(request, user, state, limited)
    try:
        removed = await state.simulator.clear_faults()
    except (SimulatorUnavailableError, SimulatorBadGatewayError):
        return _status(request, user, simulator=None, message=UNREACHABLE, level=FlashLevel.ERROR)
    return _status(
        request,
        user,
        simulator=await _current_state(state),
        message=f"Cleared {removed} fault(s). Open alarms stay until they are acknowledged.",
    )


@router.post("/demo/speed")
async def set_speed(
    request: Request,
    user: PressChanger,
    state: AppStateDep,
    limited: DemoLimit,
    rpm: Annotated[float, Form(ge=MIN_DEMO_RPM, le=MAX_DEMO_RPM)],
) -> Response:
    """Set the turret speed (10 to 100 rpm)."""
    if limited is not None:
        return await _refused(request, user, state, limited)
    try:
        simulator = await state.simulator.set_speed(rpm)
    except (SimulatorUnavailableError, SimulatorBadGatewayError):
        return _status(request, user, simulator=None, message=UNREACHABLE, level=FlashLevel.ERROR)
    return _status(
        request, user, simulator=simulator, message=f"Turret speed set to {simulator.rpm:g} rpm."
    )
