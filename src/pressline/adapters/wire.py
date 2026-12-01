"""Wire schema of revolutions entering PressLine from outside (REST push, CSV rows).

These Pydantic models describe the JSON accepted by ``POST
/api/v1/ingest/revolutions`` and are shared by the REST adapter and the API
layer (for OpenAPI). They check shape, types and the physical sanity bounds a
single value can be judged by. Rules that need context (station count of the
machine) stay in ``domain.validation``, which the ingest pipeline applies to
every record regardless of its source.
"""

from __future__ import annotations

from datetime import UTC
from typing import Annotated, Final

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, TypeAdapter

from pressline.domain.models import RevolutionRecord, SourceKind, TabletMeasurement

MAX_REVOLUTIONS_PER_REQUEST: Final = 100
MAX_STATIONS: Final = 100

MachineCode = Annotated[str, Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9_.-]+$")]
"""Letters, digits, ``_``, ``.`` and ``-``: safe in CSV, URLs and log lines."""

NonNegativeFinite = Annotated[float, Field(ge=0, allow_inf_nan=False)]
PositiveFinite = Annotated[float, Field(gt=0, allow_inf_nan=False)]


class TabletMeasurementIn(BaseModel):
    """Measured values of one tablet (one station in one revolution)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    station: Annotated[int, Field(ge=1, le=MAX_STATIONS)]
    pre_force_kn: NonNegativeFinite
    main_force_kn: NonNegativeFinite
    ejection_force_n: NonNegativeFinite
    weight_mg: PositiveFinite

    def to_domain(self) -> TabletMeasurement:
        """Convert to the domain value."""
        return TabletMeasurement(
            station=self.station,
            pre_force_kn=self.pre_force_kn,
            main_force_kn=self.main_force_kn,
            ejection_force_n=self.ejection_force_n,
            weight_mg=self.weight_mg,
        )


class RevolutionIn(BaseModel):
    """One turret revolution: machine, id, UTC-convertible timestamp and all tablets."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    machine_code: MachineCode
    revolution_id: Annotated[int, Field(ge=0)]
    ts: AwareDatetime
    turret_speed_rpm: PositiveFinite
    measurements: Annotated[list[TabletMeasurementIn], Field(min_length=1, max_length=MAX_STATIONS)]

    def to_record(self, source: SourceKind) -> RevolutionRecord:
        """Convert to a domain ``RevolutionRecord``; the timestamp is normalised to UTC."""
        return RevolutionRecord(
            machine_code=self.machine_code,
            revolution_id=self.revolution_id,
            ts=self.ts.astimezone(UTC),
            turret_speed_rpm=self.turret_speed_rpm,
            source=source,
            measurements=tuple(m.to_domain() for m in self.measurements),
        )


RevolutionPayload = (
    RevolutionIn
    | Annotated[list[RevolutionIn], Field(min_length=1, max_length=MAX_REVOLUTIONS_PER_REQUEST)]
)
"""Request body of the REST push endpoint: one revolution or a list of 1 to 100."""

REVOLUTION_PAYLOAD: Final[TypeAdapter[RevolutionPayload]] = TypeAdapter(RevolutionPayload)


def parse_revolution_payload(payload: object) -> list[RevolutionIn]:
    """Validate parsed JSON (or already built models) and always return a list.

    Raises ``pydantic.ValidationError`` with one entry per problem.
    """
    parsed = REVOLUTION_PAYLOAD.validate_python(payload)
    return [parsed] if isinstance(parsed, RevolutionIn) else list(parsed)
