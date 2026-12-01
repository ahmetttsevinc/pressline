"""Repository ports.

Services (ingest pipeline, auth, audit, API handlers) depend on these Protocols
only. The SQLAlchemy implementations live in ``pressline.persistence``; unit
tests use in-memory fakes.

All methods run inside the transaction of the ``UnitOfWork`` that owns the
repository. Nothing is visible to other transactions until ``commit``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from types import TracebackType
from typing import Any, Protocol, Self

from pressline.domain.models import (
    Alarm,
    AlarmCandidate,
    AlarmCode,
    AlarmState,
    ApiKey,
    AuditEntry,
    Batch,
    BatchState,
    Machine,
    MeasurementRow,
    Product,
    ProductFields,
    RevolutionRecord,
    Role,
    Signature,
    SignatureMeaning,
    SourceKind,
    SubgroupStats,
    User,
    ValueSummary,
)

LIVE_CHANNEL = "pressline_live"
"""PostgreSQL NOTIFY channel that carries live revolution summaries."""


class UserRepository(Protocol):
    """Users and their password hashes."""

    async def get(self, user_id: int) -> User | None:
        """Return the user with this id, if any."""
        ...

    async def get_by_username(self, username: str) -> User | None:
        """Return the user with this username, if any."""
        ...

    async def get_password_hash(self, user_id: int) -> str | None:
        """Return the stored argon2 hash for the user, if the user exists."""
        ...

    async def list(self) -> Sequence[User]:
        """Return all users ordered by username."""
        ...

    async def add(self, *, username: str, full_name: str, password_hash: str, role: Role) -> User:
        """Create a user. Raises ``ConflictError`` if the username is taken."""
        ...

    async def set_active(self, user_id: int, *, is_active: bool) -> User:
        """Activate or deactivate a user. Raises ``NotFoundError`` if unknown."""
        ...

    async def set_password_hash(self, user_id: int, password_hash: str) -> None:
        """Replace the stored password hash (used for rehash and seeding)."""
        ...


class ApiKeyRepository(Protocol):
    """Ingest API keys. Only hashes are stored; ``key_prefix`` allows lookup."""

    async def add(self, *, name: str, key_prefix: str, key_hash: str, created_by: int) -> ApiKey:
        """Store a new key."""
        ...

    async def list(self) -> Sequence[ApiKey]:
        """Return all keys, newest first, including revoked ones."""
        ...

    async def find_active_hashes(self, key_prefix: str) -> Sequence[tuple[ApiKey, str]]:
        """Return ``(key, key_hash)`` for every non-revoked key with this prefix."""
        ...

    async def revoke(self, key_id: int, *, at: datetime) -> ApiKey:
        """Mark a key as revoked. Raises ``NotFoundError`` if unknown."""
        ...


class MachineRepository(Protocol):
    """Machines (tablet presses)."""

    async def get(self, machine_id: int) -> Machine | None:
        """Return the machine with this id, if any."""
        ...

    async def get_by_code(self, code: str, *, for_update: bool = False) -> Machine | None:
        """Return the machine with this code.

        With ``for_update`` the row is locked until the transaction ends, which
        serialises ingest per machine (gap detection needs a stable last id).
        """
        ...

    async def list(self) -> Sequence[Machine]:
        """Return all machines ordered by code."""
        ...

    async def add(self, *, code: str, name: str, station_count: int) -> Machine:
        """Create a machine. Raises ``ConflictError`` if the code is taken."""
        ...

    async def advance_last_revolution(self, machine_id: int, revolution_id: int) -> None:
        """Set ``last_revolution_id`` to the larger of the stored and the given value."""
        ...


class ProductRepository(Protocol):
    """Products (recipes with specification limits)."""

    async def get(self, product_id: int) -> Product | None:
        """Return the product with this id, if any."""
        ...

    async def get_by_code(self, code: str) -> Product | None:
        """Return the product with this code, if any."""
        ...

    async def list(self) -> Sequence[Product]:
        """Return all products ordered by code."""
        ...

    async def add(self, fields: ProductFields) -> Product:
        """Create a product. Raises ``ConflictError`` if the code is taken."""
        ...

    async def update(self, product_id: int, fields: ProductFields) -> Product:
        """Replace the editable fields. Raises ``NotFoundError`` if unknown."""
        ...


class BatchRepository(Protocol):
    """Production batches."""

    async def get(self, batch_id: int, *, for_update: bool = False) -> Batch | None:
        """Return the batch with this id, optionally locking the row."""
        ...

    async def get_by_number(self, batch_number: str) -> Batch | None:
        """Return the batch with this batch number, if any."""
        ...

    async def list(
        self,
        *,
        state: BatchState | None = None,
        machine_id: int | None = None,
        limit: int = 200,
    ) -> Sequence[Batch]:
        """Return batches, newest first, optionally filtered."""
        ...

    async def get_running_for_machine(self, machine_id: int) -> Batch | None:
        """Return the machine's RUNNING batch. At most one exists (DB constraint)."""
        ...

    async def add(
        self,
        *,
        batch_number: str,
        product_id: int,
        machine_id: int,
        planned_quantity: int,
        created_by: int,
        created_at: datetime | None = None,
    ) -> Batch:
        """Create a PLANNED batch. Raises ``ConflictError`` on a duplicate batch number.

        ``created_at`` defaults to the database's current time; services pass
        their clock's time so that all timestamps of a use case agree.
        """
        ...

    async def save(self, batch: Batch) -> Batch:
        """Persist state, timestamps and ``started_by`` of an existing batch.

        Raises ``ConflictError`` if this would give a machine a second RUNNING batch.
        """
        ...


class MeasurementRepository(Protocol):
    """Revolutions and per-tablet measurements (TimescaleDB hypertable)."""

    async def add_revolution(
        self,
        *,
        machine_id: int,
        batch_id: int | None,
        record: RevolutionRecord,
        weight_stats: SubgroupStats,
        main_force_mean_kn: float,
    ) -> bool:
        """Insert one revolution with all its measurements.

        Returns ``False`` and writes nothing if ``(machine_id, revolution_id)``
        already exists (idempotent ingest).
        """
        ...

    async def subgroups(
        self, batch_id: int, *, first: int | None = None, last: int | None = None
    ) -> Sequence[SubgroupStats]:
        """Return weight subgroup statistics of a batch in chronological order.

        ``first=n`` limits to the oldest ``n`` subgroups (the SPC baseline),
        ``last=n`` to the newest ``n``. At most one of the two may be given.
        """
        ...

    async def count_revolutions(self, batch_id: int) -> int:
        """Return how many revolutions belong to the batch."""
        ...

    async def count_recent_revolutions(
        self, *, machine_id: int, batch_id: int | None, limit: int
    ) -> int:
        """Return how many revolutions ``station_force_means`` averages over.

        Counts the newest revolutions of the machine within the given batch (or
        without batch when ``batch_id`` is None), capped at ``limit``. A result
        below ``limit`` means the analysis window is not full yet.
        """
        ...

    async def weight_summary(self, batch_id: int) -> ValueSummary | None:
        """Return count / mean / sample std of all tablet weights of the batch."""
        ...

    async def station_force_means(
        self, *, machine_id: int, batch_id: int | None, last_revolutions: int | None
    ) -> Mapping[int, float]:
        """Return mean main force per station.

        Considers the newest ``last_revolutions`` revolutions of the machine
        within the given batch (or without batch when ``batch_id`` is None), or
        the whole batch when ``last_revolutions`` is None. Only stations with a
        full window of data are meaningful to callers, so the result also has
        to be read together with ``count_revolutions``.
        """
        ...

    async def list_measurements(
        self,
        batch_id: int,
        *,
        ts_from: datetime | None = None,
        ts_to: datetime | None = None,
        station: int | None = None,
        after: tuple[datetime, int, int] | None = None,
        limit: int = 500,
    ) -> Sequence[MeasurementRow]:
        """Return measurements ordered by ``(ts, revolution_id, station)``.

        ``after`` is the keyset cursor: the ``(ts, revolution_id, station)`` of
        the last row of the previous page.
        """
        ...


class AlarmRepository(Protocol):
    """Alarms."""

    async def add(
        self,
        *,
        machine_id: int,
        batch_id: int | None,
        candidate: AlarmCandidate,
        raised_at: datetime,
    ) -> Alarm:
        """Persist a new OPEN alarm."""
        ...

    async def get(self, alarm_id: int, *, for_update: bool = False) -> Alarm | None:
        """Return the alarm with this id, optionally locking the row."""
        ...

    async def list(
        self,
        *,
        state: AlarmState | None = None,
        batch_id: int | None = None,
        machine_id: int | None = None,
        limit: int = 200,
    ) -> Sequence[Alarm]:
        """Return alarms, newest first, optionally filtered."""
        ...

    async def open_keys(
        self, *, machine_id: int, batch_id: int | None
    ) -> set[tuple[AlarmCode, int | None]]:
        """Return ``(code, station)`` of every OPEN alarm of the machine and batch.

        Used for de-duplication: an alarm is not re-raised while one with the
        same key is still open.
        """
        ...

    async def count_open(
        self, *, machine_id: int | None = None, batch_id: int | None = None
    ) -> int:
        """Return the number of OPEN alarms, optionally restricted to a machine and/or batch."""
        ...

    async def count_open_high(self, batch_id: int) -> int:
        """Return the number of OPEN alarms with severity HIGH on the batch."""
        ...

    async def acknowledge(
        self, alarm_id: int, *, user_id: int, at: datetime, comment: str
    ) -> Alarm:
        """Move an alarm to ACKNOWLEDGED. Raises ``NotFoundError`` / ``ConflictError``."""
        ...


class RejectedRecordRepository(Protocol):
    """Records that failed validation. They are kept, never silently dropped."""

    async def add(
        self,
        *,
        source: SourceKind,
        payload: Mapping[str, Any],
        reason: str,
        received_at: datetime,
    ) -> int:
        """Store a rejected record and return its id."""
        ...

    async def count(self) -> int:
        """Return the number of rejected records."""
        ...


class AuditRepository(Protocol):
    """Append-only storage of the hash-chained audit trail."""

    async def lock_chain(self) -> None:
        """Take the transaction-scoped advisory lock that serialises appends."""
        ...

    async def last(self) -> AuditEntry | None:
        """Return the newest entry (the chain head), if any."""
        ...

    async def next_id(self) -> int:
        """Reserve and return the id for the next entry (it is part of the hash)."""
        ...

    async def add(self, entry: AuditEntry) -> None:
        """Insert a fully formed entry."""
        ...

    async def list(
        self,
        *,
        entity_type: str | None = None,
        entity_id: str | None = None,
        before_id: int | None = None,
        limit: int = 100,
    ) -> Sequence[AuditEntry]:
        """Return entries newest first; ``before_id`` is the keyset cursor."""
        ...

    async def list_ascending(self, *, after_id: int = 0, limit: int = 1000) -> Sequence[AuditEntry]:
        """Return entries in chain order, for verification in pages."""
        ...


class SignatureRepository(Protocol):
    """Electronic signatures."""

    async def add(
        self,
        *,
        user_id: int,
        batch_id: int,
        meaning: SignatureMeaning,
        reason: str,
        signed_at: datetime,
        audit_log_id: int,
    ) -> Signature:
        """Store a signature."""
        ...

    async def list_for_batch(self, batch_id: int) -> Sequence[Signature]:
        """Return the signatures of a batch in chronological order."""
        ...


class EventPublisher(Protocol):
    """Publishes events inside the current transaction (delivered on commit)."""

    async def publish(self, channel: str, payload: Mapping[str, Any]) -> None:
        """Queue ``payload`` (JSON, under 8000 bytes) for listeners of ``channel``."""
        ...


class UnitOfWork(Protocol):
    """One database transaction and the repositories bound to it.

    Use as ``async with uow_factory() as uow: ...; await uow.commit()``.
    Leaving the block without ``commit`` rolls back.
    """

    users: UserRepository
    api_keys: ApiKeyRepository
    machines: MachineRepository
    products: ProductRepository
    batches: BatchRepository
    measurements: MeasurementRepository
    alarms: AlarmRepository
    rejected: RejectedRecordRepository
    audit: AuditRepository
    signatures: SignatureRepository
    events: EventPublisher

    async def __aenter__(self) -> Self:
        """Begin the transaction."""
        ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Roll back anything uncommitted and release the connection."""
        ...

    async def commit(self) -> None:
        """Commit the transaction."""
        ...

    async def rollback(self) -> None:
        """Roll back the transaction."""
        ...


class UnitOfWorkFactory(Protocol):
    """Creates a fresh ``UnitOfWork`` per call."""

    def __call__(self) -> UnitOfWork:
        """Return a new, not yet entered unit of work."""
        ...
