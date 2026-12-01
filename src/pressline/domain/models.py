"""Core domain models.

Everything in this module is a plain, immutable value. There is no I/O and no
framework import here: persistence, HTTP and OPC UA all translate to and from
these types at the edges of the system.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any


class Role(StrEnum):
    """User roles. Role checks are enforced in API dependencies, never in templates."""

    OPERATOR = "operator"
    QA = "qa"
    ADMIN = "admin"


class BatchState(StrEnum):
    """Lifecycle states of a production batch (see ``domain.batch``)."""

    PLANNED = "PLANNED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    RELEASED = "RELEASED"
    REJECTED = "REJECTED"


class AlarmCode(StrEnum):
    """Alarm rule identifiers. ``SPC_RULE_n`` refers to Nelson rule ``n``."""

    WEIGHT_OUT_OF_SPEC = "WEIGHT_OUT_OF_SPEC"
    FORCE_LIMIT = "FORCE_LIMIT"
    EJECTION_HIGH = "EJECTION_HIGH"
    SPC_RULE_1 = "SPC_RULE_1"
    SPC_RULE_2 = "SPC_RULE_2"
    SPC_RULE_3 = "SPC_RULE_3"
    SPC_RULE_5 = "SPC_RULE_5"
    STATION_DEVIATION = "STATION_DEVIATION"
    DATA_GAP = "DATA_GAP"


class Severity(StrEnum):
    """Alarm severity. Open HIGH alarms block batch release."""

    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


class AlarmState(StrEnum):
    """Alarm lifecycle: raised OPEN, then ACKNOWLEDGED by a person with a comment."""

    OPEN = "OPEN"
    ACKNOWLEDGED = "ACKNOWLEDGED"


class SignatureMeaning(StrEnum):
    """What an electronic signature attests to."""

    REVIEWED = "REVIEWED"
    RELEASED = "RELEASED"
    REJECTED = "REJECTED"


class SourceKind(StrEnum):
    """Which kind of adapter delivered a revolution."""

    OPCUA = "opcua"
    CSV = "csv"
    REST = "rest"


@dataclass(frozen=True, slots=True)
class TabletMeasurement:
    """Measured values of one tablet: one station during one turret revolution."""

    station: int
    pre_force_kn: float
    main_force_kn: float
    ejection_force_n: float
    weight_mg: float


@dataclass(frozen=True, slots=True)
class RevolutionRecord:
    """One turret revolution as delivered by a data source adapter.

    ``ts`` must be timezone-aware UTC. ``measurements`` holds exactly one entry
    per station; the ingest pipeline rejects records where that is not the case.
    """

    machine_code: str
    revolution_id: int
    ts: datetime
    turret_speed_rpm: float
    source: SourceKind
    measurements: tuple[TabletMeasurement, ...]


@dataclass(frozen=True, slots=True)
class SubgroupStats:
    """Weight statistics of one SPC subgroup (= one revolution, n = station count)."""

    revolution_id: int
    ts: datetime
    n: int
    mean: float
    std: float


@dataclass(frozen=True, slots=True)
class User:
    """An application user. The password hash never leaves the persistence/auth layer."""

    id: int
    username: str
    full_name: str
    role: Role
    is_active: bool
    created_at: datetime


@dataclass(frozen=True, slots=True)
class ApiKey:
    """Metadata of an ingest API key. The secret itself is only stored hashed."""

    id: int
    name: str
    key_prefix: str
    created_by: int
    created_at: datetime
    revoked_at: datetime | None


@dataclass(frozen=True, slots=True)
class Machine:
    """A tablet press known to the platform."""

    id: int
    code: str
    name: str
    station_count: int
    last_revolution_id: int | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class Product:
    """A recipe: target weight, specification limits and force limits."""

    id: int
    code: str
    name: str
    target_weight_mg: float
    weight_lsl_mg: float
    weight_usl_mg: float
    main_force_min_kn: float
    main_force_max_kn: float
    ejection_force_max_n: float
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class Batch:
    """A production batch of one product on one machine.

    ``started_by`` is recorded so the four-eyes rule (the person who started a
    batch may not release it) can be enforced by ``domain.batch``.
    """

    id: int
    batch_number: str
    product_id: int
    machine_id: int
    state: BatchState
    planned_quantity: int
    started_at: datetime | None
    completed_at: datetime | None
    decided_at: datetime | None
    created_by: int
    started_by: int | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class AlarmCandidate:
    """An alarm a pure rule wants to raise; not yet de-duplicated or persisted."""

    code: AlarmCode
    severity: Severity
    message: str
    station: int | None = None
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Alarm:
    """A persisted alarm."""

    id: int
    batch_id: int | None
    machine_id: int
    code: AlarmCode
    severity: Severity
    station: int | None
    message: str
    details: dict[str, Any]
    raised_at: datetime
    state: AlarmState
    acknowledged_by: int | None
    acknowledged_at: datetime | None
    ack_comment: str | None


@dataclass(frozen=True, slots=True)
class AuditEntry:
    """One link of the hash-chained audit trail (see ``audit.chain``)."""

    id: int
    ts: datetime
    actor_user_id: int | None
    actor_label: str
    action: str
    entity_type: str
    entity_id: str
    payload: dict[str, Any]
    prev_hash: str
    hash: str


@dataclass(frozen=True, slots=True)
class Signature:
    """An electronic signature on a batch decision, linked to its audit entry."""

    id: int
    user_id: int
    batch_id: int
    meaning: SignatureMeaning
    reason: str
    signed_at: datetime
    audit_log_id: int


@dataclass(frozen=True, slots=True)
class ProductFields:
    """Editable attributes of a product, used for create and update."""

    code: str
    name: str
    target_weight_mg: float
    weight_lsl_mg: float
    weight_usl_mg: float
    main_force_min_kn: float
    main_force_max_kn: float
    ejection_force_max_n: float


@dataclass(frozen=True, slots=True)
class MeasurementRow:
    """A persisted tablet measurement, as returned by read queries."""

    ts: datetime
    machine_id: int
    batch_id: int | None
    revolution_id: int
    station: int
    pre_force_kn: float
    main_force_kn: float
    ejection_force_n: float
    weight_mg: float
    source: SourceKind


@dataclass(frozen=True, slots=True)
class ValueSummary:
    """Count, mean and sample standard deviation of a set of individual values."""

    count: int
    mean: float
    std: float
