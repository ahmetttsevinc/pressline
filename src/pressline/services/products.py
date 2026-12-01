"""Product (recipe) use cases: create and update are admin only, reading is open."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, fields, replace
from typing import Any

from pressline.audit.service import AuditAction, AuditService, EntityType
from pressline.auth.service import require_role
from pressline.domain.models import Product, ProductFields, Role, User
from pressline.domain.validation import validate_product_fields
from pressline.ports.repositories import UnitOfWorkFactory
from pressline.services._common import found


def product_fields_of(product: Product) -> ProductFields:
    """Return the editable fields of a stored product."""
    return ProductFields(**{f.name: getattr(product, f.name) for f in fields(ProductFields)})


def field_diff(before: ProductFields, after: ProductFields) -> dict[str, dict[str, Any]]:
    """Return ``{field: {"before": old, "after": new}}`` for every changed field."""
    old, new = asdict(before), asdict(after)
    return {
        name: {"before": old[name], "after": new[name]} for name in old if old[name] != new[name]
    }


def _normalised(product_fields: ProductFields) -> ProductFields:
    cleaned = replace(
        product_fields, code=product_fields.code.strip(), name=product_fields.name.strip()
    )
    validate_product_fields(cleaned)
    return cleaned


class ProductService:
    """Create, update, list and read products."""

    def __init__(self, uow_factory: UnitOfWorkFactory, audit: AuditService) -> None:
        self._uow_factory = uow_factory
        self._audit = audit

    async def create(self, actor: User, product_fields: ProductFields) -> Product:
        """Create a product (admin only). Raises ``ValidationError`` / ``ConflictError``."""
        require_role(actor, Role.ADMIN)
        cleaned = _normalised(product_fields)
        async with self._uow_factory() as uow:
            product = await uow.products.add(cleaned)
            await self._audit.append(
                uow,
                actor=actor,
                action=AuditAction.PRODUCT_CREATED,
                entity_type=EntityType.PRODUCT,
                entity_id=product.id,
                payload={"after": asdict(cleaned)},
            )
            await uow.commit()
        return product

    async def update(self, actor: User, product_id: int, product_fields: ProductFields) -> Product:
        """Replace a product's fields (admin only); the audit payload holds the field diff.

        An update that changes nothing writes nothing and returns the product.
        Raises ``NotFoundError``, ``ValidationError`` or ``ConflictError`` (code taken).
        """
        require_role(actor, Role.ADMIN)
        cleaned = _normalised(product_fields)
        async with self._uow_factory() as uow:
            current = found(await uow.products.get(product_id), f"product {product_id}")
            diff = field_diff(product_fields_of(current), cleaned)
            if not diff:
                return current
            product = await uow.products.update(product_id, cleaned)
            await self._audit.append(
                uow,
                actor=actor,
                action=AuditAction.PRODUCT_UPDATED,
                entity_type=EntityType.PRODUCT,
                entity_id=product.id,
                payload={"code": product.code, "changes": diff},
            )
            await uow.commit()
        return product

    async def list(self) -> Sequence[Product]:
        """Return all products ordered by code."""
        async with self._uow_factory() as uow:
            return await uow.products.list()

    async def get(self, product_id: int) -> Product:
        """Return one product or raise ``NotFoundError``."""
        async with self._uow_factory() as uow:
            return found(await uow.products.get(product_id), f"product {product_id}")
