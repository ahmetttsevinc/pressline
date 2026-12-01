"""Fixtures for the application service tests: wired services, people, master data.

Every test starts on an empty database (``uow_factory`` truncates). The clock
is a ``FixedClock`` the test can move; argon2 runs with the cheapest
parameters so that hashing is not what the suite spends its time on.
"""

from __future__ import annotations

import pytest
from tests.integration.services.service_helpers import (
    BASELINE,
    CHART_POINTS,
    PARA_500,
    PASSWORDS,
    STATIONS,
    T0,
    People,
)

from pressline.audit.service import AuditService
from pressline.auth.passwords import FAST_INSECURE_PARAMETERS, PasswordHasher
from pressline.config import Settings, SpcSettings
from pressline.domain.models import Batch, Machine, Product, Role, User
from pressline.persistence.uow import SqlAlchemyUnitOfWorkFactory
from pressline.ports.clock import FixedClock
from pressline.services import Services, build_services


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(T0)


@pytest.fixture
def hasher() -> PasswordHasher:
    return PasswordHasher(FAST_INSECURE_PARAMETERS)


@pytest.fixture
def settings() -> Settings:
    return Settings(spc=SpcSettings(baseline_subgroups=BASELINE, chart_points=CHART_POINTS))


@pytest.fixture
def services(
    uow_factory: SqlAlchemyUnitOfWorkFactory,
    clock: FixedClock,
    settings: Settings,
    hasher: PasswordHasher,
) -> Services:
    return build_services(uow_factory, clock, settings, hasher)


@pytest.fixture
def audit(services: Services) -> AuditService:
    return services.audit


@pytest.fixture
async def people(uow_factory: SqlAlchemyUnitOfWorkFactory, hasher: PasswordHasher) -> People:
    roles = {"admin": Role.ADMIN, "operator": Role.OPERATOR, "qa": Role.QA, "qa2": Role.QA}
    created: dict[str, User] = {}
    async with uow_factory() as uow:
        for username, role in roles.items():
            created[username] = await uow.users.add(
                username=username,
                full_name=f"{username.title()} Person",
                password_hash=hasher.hash(PASSWORDS[username]),
                role=role,
            )
        await uow.commit()
    return People(**created)


@pytest.fixture
async def machine(uow_factory: SqlAlchemyUnitOfWorkFactory) -> Machine:
    async with uow_factory() as uow:
        created = await uow.machines.add(code="PRESS01", name="Press 1", station_count=STATIONS)
        await uow.commit()
    return created


@pytest.fixture
async def product(uow_factory: SqlAlchemyUnitOfWorkFactory) -> Product:
    async with uow_factory() as uow:
        created = await uow.products.add(PARA_500)
        await uow.commit()
    return created


@pytest.fixture
async def planned_batch(
    services: Services, people: People, machine: Machine, product: Product
) -> Batch:
    return await services.batches.create(
        people.operator,
        batch_number="B-0001",
        product_id=product.id,
        machine_id=machine.id,
        planned_quantity=10_000,
    )


@pytest.fixture
async def running_batch(services: Services, people: People, planned_batch: Batch) -> Batch:
    return await services.batches.start(people.operator, planned_batch.id)


@pytest.fixture
async def completed_batch(services: Services, people: People, running_batch: Batch) -> Batch:
    return await services.batches.complete(people.operator, running_batch.id)
