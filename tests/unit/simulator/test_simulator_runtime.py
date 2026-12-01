"""Unit tests of the runtime parts that need no running server or loop."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from pressline.config import SimulatorSettings
from pressline.ports.clock import FixedClock
from pressline.simulator.faults import PunchWear
from pressline.simulator.model import MachineState
from pressline.simulator.runtime import PressSimulator, initial_revolution_id

CLOCK = FixedClock(datetime(2026, 1, 1, 12, 0, 0, 250000, tzinfo=UTC))


def test_configured_start_revolution_id_is_used() -> None:
    settings = SimulatorSettings(start_revolution_id=5)

    assert initial_revolution_id(settings, CLOCK) == 5


def test_start_revolution_id_zero_is_reserved() -> None:
    with pytest.raises(ValueError, match="start_revolution_id"):
        PressSimulator(SimulatorSettings(start_revolution_id=0))


def test_start_revolution_id_is_derived_from_the_wall_clock_in_centiseconds() -> None:
    settings = SimulatorSettings(start_revolution_id=None)

    assert initial_revolution_id(settings, CLOCK) == int(CLOCK.now().timestamp() * 100)
    assert initial_revolution_id(settings, CLOCK) == 176726880025


@pytest.mark.parametrize(
    ("rpm", "speed_factor", "period"), [(30.0, 1.0, 2.0), (60.0, 1.0, 1.0), (30.0, 5.0, 0.4)]
)
def test_period_is_60_over_rpm_over_speed_factor(
    rpm: float, speed_factor: float, period: float
) -> None:
    simulator = PressSimulator(SimulatorSettings(rpm=rpm, speed_factor=speed_factor))

    assert simulator.period_s == pytest.approx(period)


async def test_status_before_start() -> None:
    simulator = PressSimulator(SimulatorSettings(stations=12, rpm=40.0), clock=CLOCK)

    await simulator.add_fault(PunchWear(station=3))
    status = simulator.status()

    assert status.state is MachineState.STOPPED
    assert status.revolution_id is None
    assert status.rpm == 40.0
    assert status.station_count == 12
    assert [f.fault_id for f in status.faults] == [1]
    assert not simulator.opcua_running


async def test_speed_change_shortens_the_period() -> None:
    simulator = PressSimulator(SimulatorSettings(rpm=30.0))

    await simulator.set_speed(60.0)

    assert simulator.period_s == pytest.approx(1.0)
    with pytest.raises(ValueError, match="rpm"):
        await simulator.set_speed(120.0)
