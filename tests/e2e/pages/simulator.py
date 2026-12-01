"""Client for the simulator control API (a test fixture, not part of the UI)."""

from __future__ import annotations

from types import TracebackType
from typing import Any, Self

import httpx


class SimulatorClient:
    """Injects and clears faults through the simulator's HTTP control API.

    The control API is only published to the host by ``docker-compose.e2e.yml``.
    """

    def __init__(self, base_url: str, *, timeout: float = 5.0) -> None:
        self._http = httpx.Client(base_url=base_url, timeout=timeout)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying HTTP client."""
        self._http.close()

    def state(self) -> dict[str, Any]:
        """Return machine state, rpm, revolution id and active faults."""
        response = self._http.get("/state")
        response.raise_for_status()
        result: dict[str, Any] = response.json()
        return result

    def add_fault(self, fault_type: str, params: dict[str, Any] | None = None) -> int:
        """Activate a fault and return its id."""
        response = self._http.post("/faults", json={"type": fault_type, "params": params or {}})
        response.raise_for_status()
        fault_id: int = response.json()["fault_id"]
        return fault_id

    def clear_faults(self) -> None:
        """Remove every active fault (also resets a tripped FAULT state)."""
        self._http.delete("/faults").raise_for_status()
