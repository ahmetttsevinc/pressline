"""The SQLAlchemy unit of work: one transaction and the repositories bound to it."""

from __future__ import annotations

from types import TracebackType
from typing import Self

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pressline.persistence.notify import PgEventPublisher
from pressline.persistence.repositories import (
    SqlAlchemyAlarmRepository,
    SqlAlchemyApiKeyRepository,
    SqlAlchemyAuditRepository,
    SqlAlchemyBatchRepository,
    SqlAlchemyMachineRepository,
    SqlAlchemyMeasurementRepository,
    SqlAlchemyProductRepository,
    SqlAlchemyRejectedRecordRepository,
    SqlAlchemySignatureRepository,
    SqlAlchemyUserRepository,
)
from pressline.ports.repositories import (
    AlarmRepository,
    ApiKeyRepository,
    AuditRepository,
    BatchRepository,
    EventPublisher,
    MachineRepository,
    MeasurementRepository,
    ProductRepository,
    RejectedRecordRepository,
    SignatureRepository,
    UnitOfWorkFactory,
    UserRepository,
)


class SqlAlchemyUnitOfWork:
    """``UnitOfWork`` backed by one ``AsyncSession`` (one connection, one transaction).

    The repositories exist only inside ``async with``. Leaving the block
    without ``commit()`` rolls back, including any queued ``pg_notify``.
    After ``commit()`` the unit of work may be used again; further statements
    run in a new transaction that again needs its own ``commit()``.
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

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory
        self._session: AsyncSession | None = None

    @property
    def session(self) -> AsyncSession:
        """The active session (for persistence-internal callers and tests)."""
        if self._session is None:
            raise RuntimeError("unit of work is not active; use 'async with'")
        return self._session

    async def __aenter__(self) -> Self:
        if self._session is not None:
            raise RuntimeError("unit of work is already active")
        session = self._session_factory()
        self._session = session
        self.users = SqlAlchemyUserRepository(session)
        self.api_keys = SqlAlchemyApiKeyRepository(session)
        self.machines = SqlAlchemyMachineRepository(session)
        self.products = SqlAlchemyProductRepository(session)
        self.batches = SqlAlchemyBatchRepository(session)
        self.measurements = SqlAlchemyMeasurementRepository(session)
        self.alarms = SqlAlchemyAlarmRepository(session)
        self.rejected = SqlAlchemyRejectedRecordRepository(session)
        self.audit = SqlAlchemyAuditRepository(session)
        self.signatures = SqlAlchemySignatureRepository(session)
        self.events = PgEventPublisher(session)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        session = self.session
        self._session = None
        try:
            await session.rollback()
        finally:
            await session.close()

    async def commit(self) -> None:
        await self.session.commit()

    async def rollback(self) -> None:
        await self.session.rollback()


class SqlAlchemyUnitOfWorkFactory:
    """``UnitOfWorkFactory``: a fresh ``SqlAlchemyUnitOfWork`` per call."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    def __call__(self) -> SqlAlchemyUnitOfWork:
        return SqlAlchemyUnitOfWork(self._session_factory)


def create_uow_factory(session_factory: async_sessionmaker[AsyncSession]) -> UnitOfWorkFactory:
    """Return the ``UnitOfWorkFactory`` services depend on (typed as the port)."""
    return SqlAlchemyUnitOfWorkFactory(session_factory)
