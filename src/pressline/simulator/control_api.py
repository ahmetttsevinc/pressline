"""Control API of the simulator (PRD 6.3): machine start/stop, speed and fault injection.

No authentication: this is a test fixture reachable on the compose network
only. Payloads::

    GET    /state             -> StateResponse
    POST   /machine/start     -> StateResponse
    POST   /machine/stop      -> StateResponse
    PUT    /machine/speed     {"rpm": 60}                                     -> StateResponse
    POST   /faults            {"type": "punch_wear", "params": {"station": 7}}
                              -> 201 {"fault_id": 1}
    DELETE /faults/{fault_id} -> 204 (404 if unknown)
    DELETE /faults            -> {"removed": 3}
    GET    /healthz           -> {"status": "ok"}

Invalid fault types or parameters are rejected with 422.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from typing import Annotated, Any, Literal

import uvicorn
from fastapi import FastAPI, HTTPException, Response, status
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field

from pressline.simulator.faults import (
    MAX_DATA_GAP_REVS,
    MAX_FILL_DRIFT_RATE_MG,
    MAX_NOISE_BURST_REVS,
    MAX_NOISE_FACTOR,
    MAX_PUNCH_WEAR_RATE_KN,
    MAX_STICKING_RATE_N,
    MIN_NOISE_FACTOR,
    DataGap,
    FaultSpec,
    FaultValidationError,
    FillDrift,
    NoiseBurst,
    PunchWear,
    Sticking,
    fault_params,
)
from pressline.simulator.model import MAX_RPM, MIN_RPM, UnknownFaultError
from pressline.simulator.runtime import PressSimulator, SimulatorStatus


class _Params(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PunchWearParams(_Params):
    """Parameters of ``punch_wear``."""

    station: int = Field(ge=1)
    rate_kn_per_rev: float = Field(default=0.2, gt=0.0, le=MAX_PUNCH_WEAR_RATE_KN)


class FillDriftParams(_Params):
    """Parameters of ``fill_drift`` (rate must not be zero)."""

    rate_mg_per_rev: float = Field(
        default=1.0, ge=-MAX_FILL_DRIFT_RATE_MG, le=MAX_FILL_DRIFT_RATE_MG
    )


class StickingParams(_Params):
    """Parameters of ``sticking``."""

    station: int = Field(ge=1)
    rate_n_per_rev: float = Field(default=10.0, gt=0.0, le=MAX_STICKING_RATE_N)


class NoiseBurstParams(_Params):
    """Parameters of ``noise_burst``."""

    duration_revs: int = Field(default=20, ge=1, le=MAX_NOISE_BURST_REVS)
    factor: float = Field(default=4.0, ge=MIN_NOISE_FACTOR, le=MAX_NOISE_FACTOR)


class DataGapParams(_Params):
    """Parameters of ``data_gap``."""

    revs: int = Field(default=5, ge=1, le=MAX_DATA_GAP_REVS)


class PunchWearRequest(_Params):
    """Inject a worn punch on one station."""

    type: Literal["punch_wear"]
    params: PunchWearParams


class FillDriftRequest(_Params):
    """Inject a fill depth drift on all stations."""

    type: Literal["fill_drift"]
    params: FillDriftParams = FillDriftParams()


class StickingRequest(_Params):
    """Inject sticking (rising ejection force) on one station."""

    type: Literal["sticking"]
    params: StickingParams


class NoiseBurstRequest(_Params):
    """Inject a temporary noise burst."""

    type: Literal["noise_burst"]
    params: NoiseBurstParams = NoiseBurstParams()


class DataGapRequest(_Params):
    """Skip publishing the next revolutions."""

    type: Literal["data_gap"]
    params: DataGapParams = DataGapParams()


FaultRequest = Annotated[
    PunchWearRequest | FillDriftRequest | StickingRequest | NoiseBurstRequest | DataGapRequest,
    Field(discriminator="type"),
]


class SpeedRequest(BaseModel):
    """Body of ``PUT /machine/speed``."""

    rpm: float = Field(ge=MIN_RPM, le=MAX_RPM)


class FaultView(BaseModel):
    """An active fault."""

    id: int
    type: str
    params: dict[str, Any]
    revolutions_applied: int


class StateResponse(BaseModel):
    """Body of ``GET /state``."""

    machine_code: str
    state: str
    rpm: float
    speed_factor: float
    station_count: int
    revolution_id: int | None
    faults: list[FaultView]


class FaultCreated(BaseModel):
    """Body of ``POST /faults``."""

    fault_id: int


class FaultsCleared(BaseModel):
    """Body of ``DELETE /faults``."""

    removed: int


def to_fault_spec(request: FaultRequest) -> FaultSpec:
    """Translate a validated request into the model's fault value object."""
    match request:
        case PunchWearRequest(params=p):
            return PunchWear(station=p.station, rate_kn_per_rev=p.rate_kn_per_rev)
        case FillDriftRequest(params=p):
            return FillDrift(rate_mg_per_rev=p.rate_mg_per_rev)
        case StickingRequest(params=p):
            return Sticking(station=p.station, rate_n_per_rev=p.rate_n_per_rev)
        case NoiseBurstRequest(params=p):
            return NoiseBurst(duration_revs=p.duration_revs, factor=p.factor)
        case DataGapRequest(params=p):
            return DataGap(revs=p.revs)


def _state_response(snapshot: SimulatorStatus) -> StateResponse:
    return StateResponse(
        machine_code=snapshot.machine_code,
        state=snapshot.state.value,
        rpm=snapshot.rpm,
        speed_factor=snapshot.speed_factor,
        station_count=snapshot.station_count,
        revolution_id=snapshot.revolution_id,
        faults=[
            FaultView(
                id=fault.fault_id,
                type=fault.kind.value,
                params=fault_params(fault.spec),
                revolutions_applied=fault.revolutions_applied,
            )
            for fault in snapshot.faults
        ],
    )


def _unprocessable(location: str, message: str) -> RequestValidationError:
    """A 422 error in the same shape FastAPI uses for schema violations."""
    return RequestValidationError(
        [{"type": "value_error", "loc": ("body", location), "msg": message, "input": None}]
    )


def create_control_app(simulator: PressSimulator) -> FastAPI:
    """Build the control API bound to ``simulator``.

    Handlers are ``async def`` so they run on the event loop thread, the same
    thread as the revolution loop; no locking is needed.
    """
    app = FastAPI(
        title="PressLine simulator control API",
        description="Fault injection and machine control for the simulated tablet press.",
        version="1.0.0",
    )

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/state")
    async def get_state() -> StateResponse:
        return _state_response(simulator.status())

    @app.post("/machine/start")
    async def start_machine() -> StateResponse:
        await simulator.start_machine()
        return _state_response(simulator.status())

    @app.post("/machine/stop")
    async def stop_machine() -> StateResponse:
        await simulator.stop_machine()
        return _state_response(simulator.status())

    @app.put("/machine/speed")
    async def set_speed(body: SpeedRequest) -> StateResponse:
        await simulator.set_speed(body.rpm)
        return _state_response(simulator.status())

    @app.post("/faults", status_code=status.HTTP_201_CREATED)
    async def add_fault(body: FaultRequest) -> FaultCreated:
        try:
            fault = await simulator.add_fault(to_fault_spec(body))
        except FaultValidationError as exc:
            raise _unprocessable("params", str(exc)) from exc
        return FaultCreated(fault_id=fault.fault_id)

    @app.delete("/faults/{fault_id}", status_code=status.HTTP_204_NO_CONTENT)
    async def remove_fault(fault_id: int) -> Response:
        try:
            await simulator.remove_fault(fault_id)
        except UnknownFaultError as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, f"no active fault {fault_id}") from exc
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.delete("/faults")
    async def clear_faults() -> FaultsCleared:
        return FaultsCleared(removed=await simulator.clear_faults())

    return app


class ControlApiServer(uvicorn.Server):
    """uvicorn server for the control API that leaves signal handling to its owner.

    Plain ``uvicorn.Server`` installs its own SIGTERM/SIGINT handlers and re-raises
    the signal after shutdown, which would kill the process before the OPC UA
    server is stopped. Stop this server by setting ``should_exit = True``.
    """

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        """Do not touch process signal handlers."""
        yield


def build_control_server(simulator: PressSimulator, host: str, port: int) -> ControlApiServer:
    """Create (but do not start) a uvicorn server serving the control API."""
    config = uvicorn.Config(
        create_control_app(simulator), host=host, port=port, log_config=None, lifespan="off"
    )
    return ControlApiServer(config)
