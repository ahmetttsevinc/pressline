"""``/api/v1/products``: recipes; anyone logged in reads, admins write."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, status

from pressline.api.deps import ServicesDep, current_user, require_roles
from pressline.api.schemas.catalog import ProductIn, ProductOut
from pressline.domain.models import Role, User

router = APIRouter(prefix="/products", tags=["products"], dependencies=[Depends(current_user)])
Admin = Annotated[User, Depends(require_roles(Role.ADMIN))]


@router.get("")
async def list_products(services: ServicesDep) -> list[ProductOut]:
    """All products ordered by code."""
    return [ProductOut.model_validate(product) for product in await services.products.list()]


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_product(body: ProductIn, admin: Admin, services: ServicesDep) -> ProductOut:
    """Create a product (admin)."""
    return ProductOut.model_validate(await services.products.create(admin, body.to_fields()))


@router.get("/{product_id}")
async def get_product(product_id: int, services: ServicesDep) -> ProductOut:
    """One product."""
    return ProductOut.model_validate(await services.products.get(product_id))


@router.put("/{product_id}")
async def update_product(
    product_id: int, body: ProductIn, admin: Admin, services: ServicesDep
) -> ProductOut:
    """Replace all editable fields of a product (admin); the audit entry holds the diff."""
    product = await services.products.update(admin, product_id, body.to_fields())
    return ProductOut.model_validate(product)
