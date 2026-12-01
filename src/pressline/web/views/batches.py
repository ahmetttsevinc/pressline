"""Batches list with state filter and the "New batch" form."""

from __future__ import annotations

from http import HTTPStatus
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import Response

from pressline.api.deps import CurrentUser, ServicesDep, require_roles
from pressline.domain.errors import ConflictError, NotFoundError, ValidationError
from pressline.domain.models import BatchState, Role, User
from pressline.web.forms import FORM, FormErrors
from pressline.web.rendering import (
    FlashLevel,
    flash,
    is_htmx,
    page_or_fragment,
    see_other,
    sentence,
)

router = APIRouter()

Planner = Annotated[User, Depends(require_roles(Role.OPERATOR, Role.ADMIN))]
PLANNING_ROLES: Final = frozenset({Role.OPERATOR, Role.ADMIN})
LIST_LIMIT: Final = 200


async def _list_context(services: ServicesDep, state: BatchState | None) -> dict[str, Any]:
    batches = await services.batches.list(state=state, limit=LIST_LIMIT)
    products = await services.products.list()
    machines = await services.machines.list()
    return {
        "batches": batches,
        "products": products,
        "machines": machines,
        "product_codes": {product.id: product.code for product in products},
        "machine_codes": {machine.id: machine.code for machine in machines},
        "states": list(BatchState),
        "selected_state": state,
    }


@router.get("/batches")
async def batch_list(
    request: Request,
    user: CurrentUser,
    services: ServicesDep,
    state: str | None = None,
) -> Response:
    """All batches, newest first, optionally filtered by state."""
    selected = next((option for option in BatchState if option.value == state), None)
    return page_or_fragment(
        request,
        page="batches.html",
        fragment="partials/_batch_table.html",
        user=user,
        can_plan=user.role in PLANNING_ROLES,
        form={},
        errors={},
        **await _list_context(services, selected),
    )


@router.post("/batches")
async def create_batch(
    *,
    request: Request,
    user: Planner,
    services: ServicesDep,
    batch_number: Annotated[str, Form(max_length=100)] = "",
    product_id: Annotated[str, Form(max_length=20)] = "",
    machine_id: Annotated[str, Form(max_length=20)] = "",
    planned_quantity: Annotated[str, Form(max_length=20)] = "",
) -> Response:
    """Plan a batch (operator or admin); errors are shown in the form."""
    errors = FormErrors()
    number = errors.required("batch_number", batch_number, "Batch number")
    product = errors.integer("product_id", product_id, "Product")
    machine = errors.integer("machine_id", machine_id, "Machine")
    quantity = errors.integer("planned_quantity", planned_quantity, "Planned quantity")
    if not errors:
        try:
            batch = await services.batches.create(
                user,
                batch_number=number,
                product_id=product,
                machine_id=machine,
                planned_quantity=quantity,
            )
        except (ValidationError, ConflictError, NotFoundError) as exc:
            errors.add(FORM, sentence(str(exc)))
        else:
            flash(request, f"Batch {batch.batch_number} planned.", FlashLevel.SUCCESS)
            url = f"/batches/{batch.id}"
            if is_htmx(request):
                return Response(status_code=HTTPStatus.OK, headers={"HX-Redirect": url})
            return see_other(url)
    form = {
        "batch_number": batch_number,
        "product_id": product_id,
        "machine_id": machine_id,
        "planned_quantity": planned_quantity,
    }
    return page_or_fragment(
        request,
        page="batches.html",
        fragment="partials/_batch_form.html",
        user=user,
        status_code=HTTPStatus.OK if is_htmx(request) else HTTPStatus.UNPROCESSABLE_ENTITY,
        can_plan=True,
        form=form,
        errors=errors.messages,
        **await _list_context(services, None),
    )
