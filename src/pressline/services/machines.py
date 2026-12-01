"""Machine reads. Machines are registered by the seed, not through the API."""

from __future__ import annotations

from collections.abc import Sequence

from pressline.domain.models import Machine
from pressline.ports.repositories import UnitOfWorkFactory
from pressline.services._common import found


class MachineService:
    """Lists machines and looks them up by code."""

    def __init__(self, uow_factory: UnitOfWorkFactory) -> None:
        self._uow_factory = uow_factory

    async def list(self) -> Sequence[Machine]:
        """Return all machines ordered by code."""
        async with self._uow_factory() as uow:
            return await uow.machines.list()

    async def get_by_code(self, code: str) -> Machine:
        """Return the machine with this code or raise ``NotFoundError``."""
        async with self._uow_factory() as uow:
            return found(await uow.machines.get_by_code(code), f"machine {code}")
