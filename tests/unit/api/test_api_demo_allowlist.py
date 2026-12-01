"""The demo fault allowlist and the simulator control client."""

from __future__ import annotations

import httpx
import pytest
from pydantic import TypeAdapter

from pressline.api.demo import (
    DemoRequestRejectedError,
    SimulatorBadGatewayError,
    SimulatorControl,
    SimulatorUnavailableError,
    parse_demo_fault,
    validate_demo_rpm,
)
from pressline.simulator.control_api import FaultRequest
from pressline.simulator.faults import FaultType


@pytest.mark.parametrize(
    "body",
    [
        {"type": "punch_wear", "params": {"station": 7}},
        {"type": "fill_drift"},
        {"type": "fill_drift", "params": {"rate_mg_per_rev": -1.5}},
        {"type": "sticking", "params": {"station": 12, "rate_n_per_rev": 20}},
        {"type": "noise_burst", "params": {"duration_revs": 100, "factor": 5}},
        {"type": "data_gap", "params": {"revs": 20}},
    ],
)
def test_allowlisted_faults_are_accepted_by_the_simulator_too(body: dict[str, object]) -> None:
    fault = parse_demo_fault(body, station_count=36)

    # Whatever the proxy lets through must be valid for the simulator itself.
    TypeAdapter(FaultRequest).validate_python(fault.model_dump())


def test_the_allowlist_covers_every_simulator_fault_type() -> None:
    for fault_type in FaultType:
        body = {"type": fault_type.value, "params": {"station": 1}}
        if fault_type not in (FaultType.PUNCH_WEAR, FaultType.STICKING):
            body = {"type": fault_type.value}
        assert parse_demo_fault(body, station_count=36).type == fault_type.value


@pytest.mark.parametrize(
    "body",
    [
        {"type": "stop_machine"},
        {"params": {"station": 1}},
        {"type": "punch_wear"},
        {"type": "punch_wear", "params": {"station": 0}},
        {"type": "punch_wear", "params": {"station": 37}},
        {"type": "punch_wear", "params": {"station": 7, "rate_kn_per_rev": 0.6}},
        {"type": "fill_drift", "params": {"rate_mg_per_rev": 0.05}},
        {"type": "fill_drift", "params": {"rate_mg_per_rev": 3}},
        {"type": "sticking", "params": {"station": 1, "rate_n_per_rev": 50}},
        {"type": "noise_burst", "params": {"factor": 10}},
        {"type": "data_gap", "params": {"revs": 21}},
        {"type": "data_gap", "params": {"revs": 2}, "note": "extra"},
        "punch_wear",
        None,
    ],
)
def test_everything_else_is_rejected(body: object) -> None:
    with pytest.raises(DemoRequestRejectedError) as rejected:
        parse_demo_fault(body, station_count=36)

    assert rejected.value.to_problem().status == 400


@pytest.mark.parametrize("rpm", [9.9, 100.1, float("nan")])
def test_speed_outside_the_demo_range_is_rejected(rpm: float) -> None:
    with pytest.raises(DemoRequestRejectedError):
        validate_demo_rpm(rpm)


def control(handler: httpx.MockTransport) -> SimulatorControl:
    return SimulatorControl(httpx.AsyncClient(transport=handler, base_url="http://sim"))


async def test_connection_errors_become_503() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out", request=request)

    with pytest.raises(SimulatorUnavailableError):
        await control(httpx.MockTransport(refuse)).clear_faults()


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500, json={"detail": "boom"}),
        httpx.Response(200, content=b"not json"),
        httpx.Response(200, json={"removed": "two"}),
        httpx.Response(200, json=[1, 2]),
    ],
)
async def test_errors_and_unexpected_bodies_become_502(response: httpx.Response) -> None:
    transport = httpx.MockTransport(lambda request: response)

    with pytest.raises(SimulatorBadGatewayError):
        await control(transport).clear_faults()
