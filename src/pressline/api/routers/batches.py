"""``/api/v1/batches``: lifecycle, electronic signatures, SPC and measurements."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status

from pressline.api.deps import ServicesDep, current_user, require_roles
from pressline.api.ratelimit import RateLimit, rate_limit
from pressline.api.schemas.batches import (
    BatchCreateIn,
    BatchDetailOut,
    BatchOut,
    MeasurementOut,
    SignatureIn,
    SignatureOut,
    SpcOut,
)
from pressline.api.schemas.common import Page, decode_cursor, encode_cursor
from pressline.api.schemas.people import UserRef
from pressline.domain.errors import ValidationError
from pressline.domain.models import BatchState, Role, User
from pressline.services.batch_views import MAX_MEASUREMENT_PAGE_SIZE, MeasurementKey

router = APIRouter(prefix="/batches", tags=["batches"], dependencies=[Depends(current_user)])
Planner = Annotated[User, Depends(require_roles(Role.OPERATOR, Role.ADMIN))]
Operator = Annotated[User, Depends(require_roles(Role.OPERATOR))]
QualityAssurance = Annotated[User, Depends(require_roles(Role.QA))]


@router.get("")
async def list_batches(
    services: ServicesDep,
    state: BatchState | None = None,
    machine_id: int | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> list[BatchOut]:
    """Batches, newest first, optionally filtered by state and machine."""
    batches = await services.batches.list(state=state, machine_id=machine_id, limit=limit)
    return [BatchOut.model_validate(batch) for batch in batches]


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_batch(body: BatchCreateIn, user: Planner, services: ServicesDep) -> BatchOut:
    """Plan a batch (operator or admin); it starts in state PLANNED."""
    batch = await services.batches.create(
        user,
        batch_number=body.batch_number,
        product_id=body.product_id,
        machine_id=body.machine_id,
        planned_quantity=body.planned_quantity,
    )
    return BatchOut.model_validate(batch)


@router.get("/{batch_id}")
async def get_batch(batch_id: int, services: ServicesDep) -> BatchDetailOut:
    """The batch with product, machine, people, signatures and alarm history."""
    return BatchDetailOut.of(await services.batch_views.detail(batch_id))


@router.post("/{batch_id}/start")
async def start_batch(batch_id: int, user: Operator, services: ServicesDep) -> BatchOut:
    """Start a PLANNED batch (operator); new revolutions of its machine belong to it."""
    return BatchOut.model_validate(await services.batches.start(user, batch_id))


@router.post("/{batch_id}/complete")
async def complete_batch(batch_id: int, user: Operator, services: ServicesDep) -> BatchOut:
    """Complete a RUNNING batch (operator); it then awaits the QA decision."""
    return BatchOut.model_validate(await services.batches.complete(user, batch_id))


@router.post(
    "/{batch_id}/signatures",
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit(RateLimit.SIGNATURES))],
)
async def sign_batch(
    batch_id: int, body: SignatureIn, user: QualityAssurance, services: ServicesDep
) -> SignatureOut:
    """Release or reject a COMPLETED batch with an electronic signature (QA).

    Username and password must be entered again and belong to the logged-in
    user; a failed re-authentication is audited and answered with 401.
    """
    signature = await services.signatures.sign_batch(
        session_user=user,
        username=body.username,
        password=body.password,
        batch_id=batch_id,
        meaning=body.meaning,
        reason=body.reason,
    )
    return SignatureOut.of(signature, UserRef.model_validate(user))


@router.get("/{batch_id}/spc")
async def get_batch_spc(batch_id: int, services: ServicesDep) -> SpcOut:
    """Control limits, subgroup series, Cp/Cpk/Pp/Ppk and per-station mean main force."""
    return SpcOut.of(await services.batch_views.spc_view(batch_id))


@router.get("/{batch_id}/measurements")
async def list_batch_measurements(
    *,
    batch_id: int,
    services: ServicesDep,
    ts_from: Annotated[datetime | None, Query(alias="from")] = None,
    ts_to: Annotated[datetime | None, Query(alias="to")] = None,
    station: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_MEASUREMENT_PAGE_SIZE)] = 500,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
) -> Page[MeasurementOut]:
    """Tablet measurements ordered by time (keyset pagination).

    ``from`` is inclusive and ``to`` exclusive (ISO 8601 with timezone); pass
    ``next_cursor`` back as ``cursor`` with the same filters for the next page.
    """
    page = await services.batch_views.measurements(
        batch_id,
        ts_from=_aware(ts_from, "from"),
        ts_to=_aware(ts_to, "to"),
        station=station,
        after=_measurement_key(cursor),
        limit=limit,
    )
    next_after = page.next_after
    return Page[MeasurementOut](
        items=[MeasurementOut.model_validate(row) for row in page.rows],
        next_cursor=(
            encode_cursor([next_after[0].isoformat(), next_after[1], next_after[2]])
            if next_after
            else None
        ),
    )


def _aware(value: datetime | None, name: str) -> datetime | None:
    if value is not None and value.utcoffset() is None:
        raise ValidationError(f"'{name}' needs a timezone, e.g. 2026-03-02T08:00:00Z")
    return value


def _measurement_key(cursor: str | None) -> MeasurementKey | None:
    if cursor is None:
        return None
    match decode_cursor(cursor):
        case [str(ts), int(revolution_id), int(station)]:
            try:
                parsed = datetime.fromisoformat(ts)
            except ValueError:
                parsed = None
            if parsed is not None and parsed.utcoffset() is not None:
                return parsed, revolution_id, station
    raise ValidationError("cursor is malformed; pass back a next_cursor unchanged")
