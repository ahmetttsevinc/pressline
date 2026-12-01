"""Application services: one class per aggregate, one method per use case.

Every write use case follows the same recipe in a single unit of work:
check the actor's role, validate input, apply the domain rule, persist, and
append the audit entry, then commit. Errors are the domain errors of
``pressline.domain.errors``; the API layer maps them to problem responses.
Nothing here imports a web framework.

``build_services`` wires the whole set from a unit of work factory, a clock,
the settings and a password hasher; ``Services`` is what the API and the
seed receive.
"""

from __future__ import annotations

from dataclasses import dataclass

from pressline.audit.service import AuditService
from pressline.auth.passwords import PasswordHasher
from pressline.auth.service import AuthService
from pressline.auth.signatures import SignatureService
from pressline.config import Settings
from pressline.ports.clock import Clock
from pressline.ports.repositories import UnitOfWorkFactory
from pressline.services.alarms import AlarmService
from pressline.services.api_keys import ApiKeyService
from pressline.services.audit_trail import AuditTrailService
from pressline.services.batch_views import BatchViewService
from pressline.services.batches import BatchService
from pressline.services.csv_imports import CsvImportService
from pressline.services.dashboard import DashboardService
from pressline.services.machines import MachineService
from pressline.services.products import ProductService
from pressline.services.users import UserService


@dataclass(frozen=True, slots=True)
class Services:
    """The complete set of application services, sharing one clock and audit service."""

    audit: AuditService
    audit_trail: AuditTrailService
    auth: AuthService
    signatures: SignatureService
    users: UserService
    api_keys: ApiKeyService
    machines: MachineService
    products: ProductService
    batches: BatchService
    batch_views: BatchViewService
    alarms: AlarmService
    dashboard: DashboardService
    csv_imports: CsvImportService


def build_services(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    settings: Settings,
    hasher: PasswordHasher | None = None,
) -> Services:
    """Wire every service. ``hasher`` defaults to production argon2 parameters."""
    hasher = hasher if hasher is not None else PasswordHasher()
    audit = AuditService(clock)
    auth = AuthService(uow_factory, audit, hasher)
    return Services(
        audit=audit,
        audit_trail=AuditTrailService(uow_factory, audit),
        auth=auth,
        signatures=SignatureService(uow_factory, clock, audit, auth.credentials),
        users=UserService(uow_factory, audit, hasher),
        api_keys=ApiKeyService(uow_factory, clock, audit, hasher),
        machines=MachineService(uow_factory),
        products=ProductService(uow_factory, audit),
        batches=BatchService(uow_factory, clock, audit),
        batch_views=BatchViewService(uow_factory, settings.spc),
        alarms=AlarmService(uow_factory, clock, audit),
        dashboard=DashboardService(uow_factory, settings.spc),
        csv_imports=CsvImportService(uow_factory, audit),
    )
