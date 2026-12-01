"""SQLAlchemy implementations of the repository ports, one module per aggregate.

Every repository works on the ``AsyncSession`` of its unit of work and returns
domain dataclasses; ORM rows never leave this package.
"""

from __future__ import annotations

from pressline.persistence.repositories.alarms import SqlAlchemyAlarmRepository
from pressline.persistence.repositories.audit import (
    AUDIT_CHAIN_LOCK_KEY,
    SqlAlchemyAuditRepository,
)
from pressline.persistence.repositories.batches import SqlAlchemyBatchRepository
from pressline.persistence.repositories.machines import SqlAlchemyMachineRepository
from pressline.persistence.repositories.measurements import SqlAlchemyMeasurementRepository
from pressline.persistence.repositories.products import SqlAlchemyProductRepository
from pressline.persistence.repositories.rejected import SqlAlchemyRejectedRecordRepository
from pressline.persistence.repositories.signatures import SqlAlchemySignatureRepository
from pressline.persistence.repositories.users import (
    SqlAlchemyApiKeyRepository,
    SqlAlchemyUserRepository,
)

__all__ = [
    "AUDIT_CHAIN_LOCK_KEY",
    "SqlAlchemyAlarmRepository",
    "SqlAlchemyApiKeyRepository",
    "SqlAlchemyAuditRepository",
    "SqlAlchemyBatchRepository",
    "SqlAlchemyMachineRepository",
    "SqlAlchemyMeasurementRepository",
    "SqlAlchemyProductRepository",
    "SqlAlchemyRejectedRecordRepository",
    "SqlAlchemySignatureRepository",
    "SqlAlchemyUserRepository",
]
