"""Demo mode fault proxy: the allowlist and the client of the simulator control API.

Visitors of the public demo may disturb the simulated press, but only within
the bounds defined here, in one place (PRD 18.6). The ranges are deliberately
narrower than what the simulator itself accepts (``simulator.faults``): enough
to produce the expected alarm within seconds, not enough to make the demo
useless for the next visitor. Anything outside the allowlist is rejected with
400 before a request reaches the simulator; the simulator's control API is
never exposed (it has no authentication, it is a test fixture).

Simulator failures map to ``503`` (unreachable, timeout) and ``502`` (it
answered with an error or an unexpected body).
"""

from __future__ import annotations

from collections.abc import Mapping
from http import HTTPStatus
from typing import Annotated, Any, Final, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator
from pydantic import ValidationError as PydanticValidationError

from pressline.api.problems import ApiError
from pressline.logging import get_logger

SIMULATOR_TIMEOUT_SECONDS: Final = 3.0
MIN_DEMO_RPM: Final = 10.0
MAX_DEMO_RPM: Final = 100.0

_log = get_logger(__name__)


class DemoRequestRejectedError(ApiError):
    """A demo request outside the allowlist."""

    status = HTTPStatus.BAD_REQUEST
    title = "Demo request not allowed"
    slug = "demo-request-rejected"


class SimulatorUnavailableError(ApiError):
    """The simulator control API cannot be reached."""

    status = HTTPStatus.SERVICE_UNAVAILABLE
    title = "Simulator unavailable"
    slug = "simulator-unavailable"


class SimulatorBadGatewayError(ApiError):
    """The simulator answered with an error or a body we do not understand."""

    status = HTTPStatus.BAD_GATEWAY
    title = "Simulator error"
    slug = "simulator-error"


class _Fault(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PunchWearParams(_Fault):
    """A worn punch: main force of one station drops progressively."""

    station: int = Field(ge=1)
    rate_kn_per_rev: float = Field(default=0.2, ge=0.05, le=0.5)


class FillDriftParams(_Fault):
    """Fill depth drift on all stations (non-zero, either direction)."""

    rate_mg_per_rev: float = Field(default=1.0, ge=-2.0, le=2.0)

    @model_validator(mode="after")
    def _non_zero(self) -> FillDriftParams:
        if abs(self.rate_mg_per_rev) < 0.1:
            raise ValueError("rate_mg_per_rev must be at least 0.1 in magnitude")
        return self


class StickingParams(_Fault):
    """Sticking: the ejection force of one station rises progressively."""

    station: int = Field(ge=1)
    rate_n_per_rev: float = Field(default=10.0, ge=1.0, le=20.0)


class NoiseBurstParams(_Fault):
    """A temporary burst of measurement noise."""

    duration_revs: int = Field(default=20, ge=1, le=100)
    factor: float = Field(default=4.0, ge=1.5, le=5.0)


class DataGapParams(_Fault):
    """A few revolutions are not published (a gap in the revolution ids)."""

    revs: int = Field(default=5, ge=1, le=20)


class PunchWearFault(_Fault):
    type: Literal["punch_wear"]
    params: PunchWearParams


class FillDriftFault(_Fault):
    type: Literal["fill_drift"]
    params: FillDriftParams = FillDriftParams()


class StickingFault(_Fault):
    type: Literal["sticking"]
    params: StickingParams


class NoiseBurstFault(_Fault):
    type: Literal["noise_burst"]
    params: NoiseBurstParams = NoiseBurstParams()


class DataGapFault(_Fault):
    type: Literal["data_gap"]
    params: DataGapParams = DataGapParams()


DemoFault = Annotated[
    PunchWearFault | FillDriftFault | StickingFault | NoiseBurstFault | DataGapFault,
    Field(discriminator="type"),
]
"""The allowlist: these five fault types with the parameter ranges above, nothing else."""

DEMO_FAULT: Final[TypeAdapter[DemoFault]] = TypeAdapter(DemoFault)
ALLOWED_FAULT_TYPES: Final = ("punch_wear", "fill_drift", "sticking", "noise_burst", "data_gap")


def parse_demo_fault(body: object, *, station_count: int) -> DemoFault:
    """Validate a fault request against the allowlist or raise ``DemoRequestRejectedError``."""
    try:
        fault = DEMO_FAULT.validate_python(body)
    except PydanticValidationError as exc:
        errors = [
            {
                "loc": [str(part) for part in error["loc"]],
                "msg": error["msg"],
                "type": error["type"],
            }
            for error in exc.errors()
        ]
        raise DemoRequestRejectedError(
            f"only these fault types are allowed, with bounded parameters: "
            f"{', '.join(ALLOWED_FAULT_TYPES)}",
            errors=errors,
        ) from exc
    station = getattr(fault.params, "station", None)
    if station is not None and station > station_count:
        raise DemoRequestRejectedError(f"station must be between 1 and {station_count}")
    return fault


def validate_demo_rpm(rpm: float) -> float:
    """Return ``rpm`` if it is in the demo speed range, else raise ``DemoRequestRejectedError``."""
    if not MIN_DEMO_RPM <= rpm <= MAX_DEMO_RPM:
        raise DemoRequestRejectedError(
            f"rpm must be between {MIN_DEMO_RPM:g} and {MAX_DEMO_RPM:g}, got {rpm:g}"
        )
    return rpm


class SimulatorFault(BaseModel):
    """An active fault as reported by the simulator."""

    id: int
    type: str
    params: dict[str, Any]
    revolutions_applied: int


class SimulatorState(BaseModel):
    """The simulator's ``GET /state`` body (the fields the demo panel shows)."""

    machine_code: str
    state: str
    rpm: float
    station_count: int
    revolution_id: int | None
    faults: list[SimulatorFault]


class SimulatorControl:
    """Client of the simulator control API, restricted to what the demo panel needs."""

    def __init__(self, http: httpx.AsyncClient) -> None:
        self._http = http

    async def state(self) -> SimulatorState:
        """Return the machine state and the active faults."""
        return _state(await self._call("GET", "/state"))

    async def add_fault(self, fault: DemoFault) -> int:
        """Inject an allowlisted fault and return the simulator's fault id."""
        body = await self._call("POST", "/faults", fault.model_dump())
        return int(_field(body, "fault_id"))

    async def clear_faults(self) -> int:
        """Remove all active faults and return how many there were."""
        return int(_field(await self._call("DELETE", "/faults"), "removed"))

    async def set_speed(self, rpm: float) -> SimulatorState:
        """Set the turret speed (already validated against the demo range)."""
        return _state(await self._call("PUT", "/machine/speed", {"rpm": validate_demo_rpm(rpm)}))

    async def _call(self, method: str, path: str, json: object | None = None) -> Any:
        try:
            response = await self._http.request(
                method, path, json=json, timeout=SIMULATOR_TIMEOUT_SECONDS
            )
        except httpx.TransportError as exc:
            _log.warning("simulator_unreachable", path=path, error=str(exc))
            raise SimulatorUnavailableError("the simulator cannot be reached") from exc
        if response.is_error:
            _log.warning("simulator_error", path=path, status=response.status_code)
            raise SimulatorBadGatewayError(
                f"the simulator answered {method} {path} with HTTP {response.status_code}"
            )
        try:
            return response.json()
        except ValueError as exc:
            raise SimulatorBadGatewayError("the simulator answered with invalid JSON") from exc


def _state(body: object) -> SimulatorState:
    try:
        return SimulatorState.model_validate(body)
    except PydanticValidationError as exc:
        raise SimulatorBadGatewayError("the simulator's state has an unexpected shape") from exc


def _field(body: object, name: str) -> Any:
    if not isinstance(body, Mapping) or not isinstance(body.get(name), int):
        raise SimulatorBadGatewayError(f"the simulator's answer lacks {name!r}")
    return body[name]
