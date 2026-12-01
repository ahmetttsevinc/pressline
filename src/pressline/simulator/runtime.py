"""Simulator runtime: owns the press model, the OPC UA server and the revolution loop.

The revolution loop is scheduled against monotonic deadlines
(``deadline += period``), so the average revolution rate does not drift with
the time spent publishing. Speed changes take effect from the next revolution.

Machine states:

* ``STOPPED``: no revolutions are produced, the revolution counter stands still.
* ``RUNNING``: one revolution per period.
* ``FAULT``: entered when a revolution has an ejection force at or above the
  hard trip limit (``EJECTION_TRIP_LIMIT_N``; with default parameters only a
  ``sticking`` fault gets there, after about 65 revolutions at its default
  rate). Like a real press interlock, the machine then stops producing.
  Removing a fault (``remove_fault``/``clear_faults``) or an explicit
  ``start_machine`` resets the trip and the machine runs again; if the cause is
  still active it trips again on the next revolution.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from dataclasses import dataclass

from pressline.config import SimulatorSettings
from pressline.logging import get_logger
from pressline.ports.clock import Clock, SystemClock
from pressline.simulator.faults import ActiveFault, FaultSpec, fault_params
from pressline.simulator.model import MachineState, PressModel, RevolutionSample
from pressline.simulator.opcua_server import PressOpcUaServer

log = get_logger(__name__)

EJECTION_TRIP_LIMIT_N = 1000.0
"""Hard ejection force interlock, well above the 600 N product alarm limit."""
MAX_LAG_PERIODS = 3
"""When the loop falls further behind than this, it resynchronises instead of bursting."""

RevolutionListener = Callable[[RevolutionSample], None]


@dataclass(frozen=True, slots=True)
class SimulatorStatus:
    """Snapshot of the simulator as reported by the control API."""

    machine_code: str
    state: MachineState
    rpm: float
    speed_factor: float
    station_count: int
    revolution_id: int | None
    """Id of the last produced revolution (published or not); ``None`` before the first."""
    faults: tuple[ActiveFault, ...]


def initial_revolution_id(settings: SimulatorSettings, clock: Clock) -> int:
    """First revolution id: the configured one, else derived from the wall clock.

    ``int(unix_time * 100)`` grows faster than any supported revolution rate, so
    ids keep increasing across simulator restarts (see ADR 0009).
    """
    if settings.start_revolution_id is not None:
        if settings.start_revolution_id < 1:
            raise ValueError("start_revolution_id must be >= 1 (0 means 'no revolution yet')")
        return settings.start_revolution_id
    return int(clock.now().timestamp() * 100)


class PressSimulator:
    """The running simulated press.

    Lifecycle: ``await start()`` starts the OPC UA server and the revolution
    loop (the machine is RUNNING if ``settings.autostart``), ``await stop()``
    stops both. All methods must be called from the event loop thread.
    """

    def __init__(
        self,
        settings: SimulatorSettings,
        *,
        clock: Clock | None = None,
        ejection_trip_limit_n: float = EJECTION_TRIP_LIMIT_N,
    ) -> None:
        self._settings = settings
        self._clock = clock if clock is not None else SystemClock()
        self._trip_limit_n = ejection_trip_limit_n
        self._model = PressModel(
            seed=settings.seed,
            stations=settings.stations,
            rpm=settings.rpm,
            product=settings.product,
        )
        self._state = MachineState.STOPPED
        self._next_revolution_id = initial_revolution_id(settings, self._clock)
        self._last_revolution_id: int | None = None
        self._last_published: RevolutionSample | None = None
        self._opcua: PressOpcUaServer | None = None
        self._loop_task: asyncio.Task[None] | None = None
        self._wake = asyncio.Event()
        self._listeners: list[RevolutionListener] = []

    @property
    def settings(self) -> SimulatorSettings:
        """The settings this simulator was built from."""
        return self._settings

    @property
    def state(self) -> MachineState:
        """Current machine state."""
        return self._state

    @property
    def period_s(self) -> float:
        """Wall time between two revolutions: ``60 / rpm / speed_factor``."""
        return 60.0 / self._model.rpm / self._settings.speed_factor

    @property
    def opcua_running(self) -> bool:
        """True while the OPC UA server accepts connections."""
        return self._opcua is not None and self._opcua.running

    def status(self) -> SimulatorStatus:
        """Return a consistent snapshot of state, speed, faults and revolution id."""
        return SimulatorStatus(
            machine_code=self._settings.machine_code,
            state=self._state,
            rpm=self._model.rpm,
            speed_factor=self._settings.speed_factor,
            station_count=self._model.stations,
            revolution_id=self._last_revolution_id,
            faults=self._model.active_faults,
        )

    async def start(self) -> None:
        """Start the OPC UA server and the revolution loop."""
        if self._loop_task is not None:
            raise RuntimeError("simulator already started")
        if self._settings.autostart:
            self._state = MachineState.RUNNING
        await self.start_opcua_server()
        self._loop_task = asyncio.create_task(self._run(), name="press-revolution-loop")
        log.info(
            "simulator_started",
            state=self._state.value,
            rpm=self._model.rpm,
            speed_factor=self._settings.speed_factor,
            next_revolution_id=self._next_revolution_id,
        )

    async def stop(self) -> None:
        """Stop the revolution loop and the OPC UA server. Safe to call twice."""
        task, self._loop_task = self._loop_task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await self.stop_opcua_server()
        log.info("simulator_stopped", last_revolution_id=self._last_revolution_id)

    async def start_opcua_server(self) -> None:
        """(Re)start the OPC UA server on the configured endpoint.

        Revolutions produced while the server is down are lost for OPC UA clients,
        exactly as with a real machine whose server restarts. A restarted server
        starts with the last published revolution; a fresh one with
        ``RevolutionId`` 0, meaning "no revolution yet".
        """
        if self.opcua_running:
            return
        server = PressOpcUaServer(
            endpoint=self._settings.opcua_endpoint,
            namespace_uri=self._settings.opcua_namespace,
            station_count=self._model.stations,
        )
        await server.start(self._state, self._model.rpm)
        if self._last_published is not None:
            await server.publish_revolution(self._last_published)
        self._opcua = server

    async def stop_opcua_server(self) -> None:
        """Stop the OPC UA server; the machine itself keeps its state."""
        server, self._opcua = self._opcua, None
        if server is not None:
            await server.stop()

    async def start_machine(self) -> None:
        """Run the machine (from STOPPED, or reset a FAULT trip)."""
        await self._set_state(MachineState.RUNNING)

    async def stop_machine(self) -> None:
        """Stop the machine: no revolutions until ``start_machine``."""
        await self._set_state(MachineState.STOPPED)

    async def set_speed(self, rpm: float) -> None:
        """Change the turret speed (10 to 100 rpm, ``ValueError`` otherwise)."""
        self._model.set_rpm(rpm)
        log.info("speed_changed", rpm=self._model.rpm)
        if self._opcua is not None:
            await self._opcua.set_rpm(self._model.rpm)

    async def add_fault(self, spec: FaultSpec) -> ActiveFault:
        """Activate a fault; raises ``FaultValidationError`` for an unknown station."""
        fault = self._model.add_fault(spec)
        log.info(
            "fault_added", fault_id=fault.fault_id, type=spec.kind.value, params=fault_params(spec)
        )
        return fault

    async def remove_fault(self, fault_id: int) -> ActiveFault:
        """Remove one fault (``UnknownFaultError`` if absent) and reset a FAULT trip."""
        fault = self._model.remove_fault(fault_id)
        log.info("fault_removed", fault_id=fault_id, type=fault.kind.value)
        await self._reset_trip()
        return fault

    async def clear_faults(self) -> int:
        """Remove all faults, reset a FAULT trip and return how many were removed."""
        count = self._model.clear_faults()
        log.info("faults_cleared", count=count)
        await self._reset_trip()
        return count

    def add_listener(self, listener: RevolutionListener) -> Callable[[], None]:
        """Call ``listener`` with every published revolution; returns an unsubscribe function."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    async def _reset_trip(self) -> None:
        if self._state is MachineState.FAULT:
            await self._set_state(MachineState.RUNNING)

    async def _set_state(self, state: MachineState) -> None:
        if state is self._state:
            return
        log.info("machine_state_changed", old=self._state.value, new=state.value)
        self._state = state
        if state is MachineState.RUNNING:
            self._wake.set()
        if self._opcua is not None:
            await self._opcua.set_state(state)

    async def _run(self) -> None:
        """Produce revolutions on monotonic deadlines while the machine is RUNNING."""
        loop = asyncio.get_running_loop()
        deadline = loop.time()
        while True:
            if self._state is not MachineState.RUNNING:
                self._wake.clear()
                await self._wake.wait()
                deadline = loop.time()
                continue
            period = self.period_s
            deadline += period
            now = loop.time()
            if now - deadline > MAX_LAG_PERIODS * period:
                deadline = now
            await asyncio.sleep(max(0.0, deadline - now))
            if self._state is MachineState.RUNNING:
                try:
                    await self._produce_revolution()
                except Exception:
                    log.exception("revolution_failed", revolution_id=self._last_revolution_id)

    async def _produce_revolution(self) -> None:
        revolution_id = self._next_revolution_id
        self._next_revolution_id += 1
        sample = self._model.next_revolution(revolution_id, self._clock.now())
        self._last_revolution_id = revolution_id
        if sample.publish:
            self._last_published = sample
            if self._opcua is not None:
                await self._opcua.publish_revolution(sample)
            for listener in list(self._listeners):
                listener(sample)
        peak = max(sample.ejection_force_n)
        if peak >= self._trip_limit_n:
            log.warning(
                "ejection_force_trip",
                revolution_id=revolution_id,
                ejection_force_n=peak,
                limit_n=self._trip_limit_n,
            )
            await self._set_state(MachineState.FAULT)
