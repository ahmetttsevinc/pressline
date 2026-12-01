"""Data source port.

A data source adapter turns some external system (an OPC UA server, an uploaded
CSV file, a REST payload) into a stream of ``RevolutionRecord`` values. Adapters
are discovered through the ``pressline.adapters`` entry point group, so a new
source is a new package and needs no change in the core.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Protocol, runtime_checkable

from pressline.domain.models import RevolutionRecord


@runtime_checkable
class DataSourceAdapter(Protocol):
    """Contract every data source adapter fulfils."""

    name: str

    async def start(self) -> None:
        """Acquire resources (connect, open, parse). Must be called before ``revolutions``."""
        ...

    def revolutions(self) -> AsyncIterator[RevolutionRecord]:
        """Yield revolutions. Finite for batch sources, endless for live sources."""
        ...

    async def stop(self) -> None:
        """Release resources. Safe to call more than once."""
        ...
