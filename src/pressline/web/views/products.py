"""Products (recipes): list for everyone, create and edit for admins."""

from __future__ import annotations

from dataclasses import asdict
from http import HTTPStatus
from typing import Annotated, Final

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from pressline.api.deps import CurrentUser, ServicesDep, require_roles
from pressline.domain.errors import ConflictError, ValidationError
from pressline.domain.models import Product, ProductFields, Role, User
from pressline.services.products import product_fields_of
from pressline.web.forms import FORM, FormErrors
from pressline.web.rendering import FlashLevel, flash, render, see_other, sentence

router = APIRouter()

Admin = Annotated[User, Depends(require_roles(Role.ADMIN))]

FIELDS: Final = (
    ("code", "Code", "text", ""),
    ("name", "Name", "text", ""),
    ("target_weight_mg", "Target weight", "number", "mg"),
    ("weight_lsl_mg", "Weight LSL", "number", "mg"),
    ("weight_usl_mg", "Weight USL", "number", "mg"),
    ("main_force_min_kn", "Main force min", "number", "kN"),
    ("main_force_max_kn", "Main force max", "number", "kN"),
    ("ejection_force_max_n", "Ejection force max", "number", "N"),
)
"""Form fields: name, label, input kind, unit."""


LABELS: Final = {name: label for name, label, *_ in FIELDS}


class ProductForm:
    """The submitted product form: raw values for re-display, parsed fields, errors."""

    def __init__(self, raw: dict[str, str]) -> None:
        self.raw = raw
        self.errors = FormErrors()

        def number(name: str) -> float:
            return self.errors.number(name, raw.get(name, ""), LABELS[name])

        self.fields = ProductFields(
            code=self.errors.required("code", raw.get("code", ""), LABELS["code"]),
            name=self.errors.required("name", raw.get("name", ""), LABELS["name"]),
            target_weight_mg=number("target_weight_mg"),
            weight_lsl_mg=number("weight_lsl_mg"),
            weight_usl_mg=number("weight_usl_mg"),
            main_force_min_kn=number("main_force_min_kn"),
            main_force_max_kn=number("main_force_max_kn"),
            ejection_force_max_n=number("ejection_force_max_n"),
        )


def _raw(product: Product | None) -> dict[str, str]:
    if product is None:
        return {name: "" for name, *_ in FIELDS}
    return {
        name: f"{value:g}" if isinstance(value, float) else str(value)
        for name, value in asdict(product_fields_of(product)).items()
    }


async def _list_page(
    request: Request,
    user: User,
    services: ServicesDep,
    *,
    form: dict[str, str] | None = None,
    errors: dict[str, str] | None = None,
    status_code: int = HTTPStatus.OK,
) -> Response:
    return render(
        request,
        "products.html",
        user=user,
        status_code=status_code,
        products=await services.products.list(),
        can_edit=user.role is Role.ADMIN,
        fields=FIELDS,
        form=form if form is not None else _raw(None),
        errors=errors or {},
    )


@router.get("/products")
async def product_list(request: Request, user: CurrentUser, services: ServicesDep) -> Response:
    """All products; admins also get the "New product" form."""
    return await _list_page(request, user, services)


@router.post("/products")
async def create_product(request: Request, admin: Admin, services: ServicesDep) -> Response:
    """Create a product (admin)."""
    form = ProductForm(await _submitted(request))
    if not form.errors:
        try:
            product = await services.products.create(admin, form.fields)
        except (ValidationError, ConflictError) as exc:
            form.errors.add(FORM, sentence(str(exc)))
        else:
            flash(request, f"Product {product.code} created.", FlashLevel.SUCCESS)
            return see_other("/products")
    return await _list_page(
        request,
        admin,
        services,
        form=form.raw,
        errors=form.errors.messages,
        status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
    )


def _edit_page(
    *,
    request: Request,
    admin: User,
    product: Product,
    form: dict[str, str],
    errors: dict[str, str],
    status_code: int = HTTPStatus.OK,
) -> Response:
    return render(
        request,
        "product_edit.html",
        user=admin,
        status_code=status_code,
        product=product,
        fields=FIELDS,
        form=form,
        errors=errors,
    )


@router.get("/products/{product_id}/edit")
async def edit_product_form(
    request: Request, product_id: int, admin: Admin, services: ServicesDep
) -> Response:
    """The edit form of one product (admin)."""
    product = await services.products.get(product_id)
    return _edit_page(request=request, admin=admin, product=product, form=_raw(product), errors={})


@router.post("/products/{product_id}")
async def update_product(
    request: Request, product_id: int, admin: Admin, services: ServicesDep
) -> Response:
    """Save the edited product (admin); the audit entry holds the field diff."""
    product = await services.products.get(product_id)
    form = ProductForm(await _submitted(request))
    if not form.errors:
        try:
            saved = await services.products.update(admin, product_id, form.fields)
        except (ValidationError, ConflictError) as exc:
            form.errors.add(FORM, sentence(str(exc)))
        else:
            flash(request, f"Product {saved.code} saved.", FlashLevel.SUCCESS)
            return see_other("/products")
    return _edit_page(
        request=request,
        admin=admin,
        product=product,
        form=form.raw,
        errors=form.errors.messages,
        status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
    )


async def _submitted(request: Request) -> dict[str, str]:
    """The product fields of the posted form (already parsed and cached by FastAPI)."""
    data = await request.form()
    return {
        name: value[:200] if isinstance(value := data.get(name, ""), str) else ""
        for name, *_ in FIELDS
    }
