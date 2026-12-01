"""``/api/v1/machines``: the registered presses (read-only)."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from pressline.api.deps import ServicesDep, current_user
from pressline.api.schemas.catalog import MachineOut

router = APIRouter(prefix="/machines", tags=["machines"], dependencies=[Depends(current_user)])


@router.get("")
async def list_machines(services: ServicesDep) -> list[MachineOut]:
    """All machines ordered by code."""
    return [MachineOut.model_validate(machine) for machine in await services.machines.list()]


@router.get("/{code}")
async def get_machine(code: str, services: ServicesDep) -> MachineOut:
    """One machine by its code."""
    return MachineOut.model_validate(await services.machines.get_by_code(code))
