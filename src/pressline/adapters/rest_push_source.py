"""REST push data source: revolutions posted as JSON by a client with an API key.

The web layer authenticates the request and hands the parsed JSON body to
``RestPushAdapter``; the adapter validates it against the wire schema
(``adapters.wire``) and yields one ``RevolutionRecord`` per revolution, which
the endpoint feeds through the ingest pipeline. Idempotency on
``(machine_code, revolution_id)`` is the pipeline's job.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from pressline.adapters.wire import RevolutionIn, parse_revolution_payload
from pressline.domain.models import RevolutionRecord, SourceKind


class RestPushAdapter:
    """``DataSourceAdapter`` over one already parsed request body.

    ``payload`` is a JSON object (one revolution), a JSON array of 1 to 100
    revolutions, or ``RevolutionIn`` model(s). Invalid payloads raise
    ``pydantic.ValidationError`` from the constructor, so the API can answer
    with a 422 before anything is ingested.
    """

    def __init__(self, name: str = "rest", *, payload: object) -> None:
        self.name = name
        self._revolutions: list[RevolutionIn] = parse_revolution_payload(payload)

    @property
    def count(self) -> int:
        """Number of revolutions in the payload."""
        return len(self._revolutions)

    async def start(self) -> None:
        """Nothing to acquire: the payload was validated on construction."""

    async def revolutions(self) -> AsyncIterator[RevolutionRecord]:
        """Yield the revolutions in payload order, with source ``rest``."""
        for revolution in self._revolutions:
            yield revolution.to_record(SourceKind.REST)

    async def stop(self) -> None:
        """Nothing to release."""
