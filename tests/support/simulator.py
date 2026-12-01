"""Run the simulated press in-process for tests.

``running_simulator`` starts a ``PressSimulator`` (OPC UA server on a free
localhost port, revolution loop with a high ``speed_factor``) and optionally the
control API over HTTP, and stops everything on exit.

Usage as a context manager::

    from tests.support.simulator import running_simulator, wait_for

    async def test_something() -> None:
        async with running_simulator(speed_factor=20.0) as sim:
            # sim.opcua_endpoint == "opc.tcp://127.0.0.1:<port>/pressline/"
            # sim.namespace_uri  == "urn:pressline:simulator"
            await wait_for(lambda: sim.status().revolution_id is not None)

Usage as a pytest fixture::

    @pytest.fixture
    async def sim() -> AsyncIterator[RunningSimulator]:
        async with running_simulator() as running:
            yield running

Server restart on the same port (e.g. adapter reconnect tests)::

    await sim.stop_opcua_server()      # clients lose the connection
    ...                                 # the machine keeps running, ids keep counting
    await sim.start_opcua_server()     # same endpoint, fresh address space

Pass ``control_api=True`` to also serve the control API on a free port
(``sim.control_url``); for in-process API tests prefer
``httpx.ASGITransport(app=create_control_app(sim.simulator))``.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

from pressline.config import SimulatorSettings
from pressline.simulator.control_api import ControlApiServer, build_control_server
from pressline.simulator.runtime import PressSimulator, SimulatorStatus

LOCALHOST = "127.0.0.1"


def free_port() -> int:
    """Return a TCP port on localhost that was free a moment ago."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((LOCALHOST, 0))
        port: int = sock.getsockname()[1]
        return port


async def wait_for(
    predicate: Callable[[], bool], *, within: float = 5.0, interval: float = 0.01
) -> None:
    """Poll ``predicate`` until it is true; raise ``TimeoutError`` after ``within`` seconds."""
    deadline = time.monotonic() + within
    while not predicate():
        if time.monotonic() > deadline:
            raise TimeoutError(f"condition not met within {within} s")
        await asyncio.sleep(interval)


def simulator_settings(*, speed_factor: float = 20.0, **overrides: Any) -> SimulatorSettings:
    """Settings for an in-process simulator on a free localhost OPC UA port.

    Defaults: ``speed_factor`` 20 (one revolution per 100 ms at 30 rpm),
    ``start_revolution_id`` 1000, ``autostart`` true. ``overrides`` are passed to
    ``SimulatorSettings`` and win over these defaults.
    """
    values: dict[str, Any] = {
        "speed_factor": speed_factor,
        "start_revolution_id": 1000,
        "opcua_endpoint": f"opc.tcp://{LOCALHOST}:{free_port()}/pressline/",
        "control_host": LOCALHOST,
        "control_port": free_port(),
    }
    values.update(overrides)
    return SimulatorSettings(**values)


@dataclass(frozen=True)
class RunningSimulator:
    """Handle to a simulator started by ``running_simulator``."""

    simulator: PressSimulator
    control_url: str | None
    """Base URL of the control API, or ``None`` if it was not started."""

    @property
    def settings(self) -> SimulatorSettings:
        """Settings the simulator runs with."""
        return self.simulator.settings

    @property
    def opcua_endpoint(self) -> str:
        """OPC UA endpoint URL clients connect to."""
        return self.simulator.settings.opcua_endpoint

    @property
    def namespace_uri(self) -> str:
        """Namespace URI of the press nodes."""
        return self.simulator.settings.opcua_namespace

    def status(self) -> SimulatorStatus:
        """Current simulator snapshot."""
        return self.simulator.status()

    async def stop_opcua_server(self) -> None:
        """Stop the OPC UA server; the machine keeps producing revolutions."""
        await self.simulator.stop_opcua_server()

    async def start_opcua_server(self) -> None:
        """Start the OPC UA server again on the same endpoint and port."""
        await self.simulator.start_opcua_server()

    async def restart_opcua_server(self) -> None:
        """Stop and immediately restart the OPC UA server on the same port."""
        await self.stop_opcua_server()
        await self.start_opcua_server()


@contextlib.asynccontextmanager
async def running_simulator(
    *,
    speed_factor: float = 20.0,
    control_api: bool = False,
    **overrides: Any,
) -> AsyncIterator[RunningSimulator]:
    """Start a simulator in-process and stop it on exit (see module docstring)."""
    settings = simulator_settings(speed_factor=speed_factor, **overrides)
    simulator = PressSimulator(settings)
    await simulator.start()
    api: ControlApiServer | None = None
    api_task: asyncio.Task[None] | None = None
    control_url: str | None = None
    try:
        if control_api:
            api = build_control_server(simulator, settings.control_host, settings.control_port)
            api_task = asyncio.create_task(api.serve())
            await wait_for(lambda: api is not None and api.started, within=10.0)
            control_url = f"http://{settings.control_host}:{settings.control_port}"
        yield RunningSimulator(simulator=simulator, control_url=control_url)
    finally:
        if api is not None and api_task is not None:
            api.should_exit = True
            await api_task
        await simulator.stop()
