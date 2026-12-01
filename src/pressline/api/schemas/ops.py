"""Health, version and the demo control panel."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from pressline.api.demo import MAX_DEMO_RPM, MIN_DEMO_RPM
from pressline.api.schemas.common import ApiModel, InputModel
from pressline.persistence.migrations import MigrationStatus


class HealthOut(ApiModel):
    """Liveness: the process answers."""

    status: Literal["ok"] = "ok"


class ReadyOut(ApiModel):
    """Readiness: database reachable and schema compatible with this image."""

    status: Literal["ready"] = "ready"
    database: Literal["ok"] = "ok"
    migrations: MigrationStatus


class VersionOut(ApiModel):
    """Build information baked into the image."""

    version: str
    git_sha: str
    built_at: str


class DemoFaultOut(ApiModel):
    """An active simulator fault."""

    id: int
    type: str
    params: dict[str, Any]
    revolutions_applied: int


class DemoStateOut(ApiModel):
    """The simulated press as the demo panel shows it."""

    machine_code: str
    state: str
    rpm: float
    station_count: int
    revolution_id: int | None
    faults: list[DemoFaultOut]


class DemoFaultCreatedOut(ApiModel):
    """The simulator's id of the injected fault."""

    fault_id: int


class DemoFaultsClearedOut(ApiModel):
    """How many faults were removed."""

    removed: int


class DemoSpeedIn(InputModel):
    """Turret speed for the demo speed slider (out of range: 400, like any demo request)."""

    rpm: float = Field(allow_inf_nan=False, description=f"{MIN_DEMO_RPM:g} to {MAX_DEMO_RPM:g} rpm")
