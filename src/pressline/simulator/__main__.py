"""Entry point: ``python -m pressline.simulator``.

Runs the OPC UA server, the revolution loop and the control API (uvicorn) in
one event loop. SIGTERM and SIGINT trigger a graceful shutdown: the control
API stops accepting requests, then the revolution loop and the OPC UA server
are stopped.
"""

from __future__ import annotations

import asyncio
import signal

from pressline.config import Settings, get_settings
from pressline.logging import configure_logging, get_logger
from pressline.simulator.control_api import build_control_server
from pressline.simulator.runtime import PressSimulator

log = get_logger("pressline.simulator")


async def serve(settings: Settings) -> None:
    """Run the simulator until SIGTERM/SIGINT, or until the control API exits."""
    sim_settings = settings.simulator
    simulator = PressSimulator(sim_settings)
    api = build_control_server(simulator, sim_settings.control_host, sim_settings.control_port)
    shutdown = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, shutdown.set)

    await simulator.start()
    api_task = asyncio.create_task(api.serve(), name="control-api")
    shutdown_task = asyncio.create_task(shutdown.wait(), name="shutdown-signal")
    try:
        await asyncio.wait({api_task, shutdown_task}, return_when=asyncio.FIRST_COMPLETED)
        log.info("simulator_shutting_down")
        api.should_exit = True
        await api_task
    finally:
        shutdown_task.cancel()
        await simulator.stop()


def main() -> None:
    """Load settings, configure logging and run the simulator."""
    settings = get_settings()
    configure_logging(settings.log_level, json_output=settings.log_json)
    asyncio.run(serve(settings))


if __name__ == "__main__":
    main()
