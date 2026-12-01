"""Products (recipes with specification limits)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict

from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from pressline.domain.errors import NotFoundError
from pressline.domain.models import Product, ProductFields
from pressline.persistence.repositories._common import integrity_errors_as_domain
from pressline.persistence.tables import DbProduct


def _product(row: DbProduct) -> Product:
    return Product(
        id=row.id,
        code=row.code,
        name=row.name,
        target_weight_mg=row.target_weight_mg,
        weight_lsl_mg=row.weight_lsl_mg,
        weight_usl_mg=row.weight_usl_mg,
        main_force_min_kn=row.main_force_min_kn,
        main_force_max_kn=row.main_force_max_kn,
        ejection_force_max_n=row.ejection_force_max_n,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class SqlAlchemyProductRepository:
    """``ProductRepository`` on the ``products`` table."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get(self, product_id: int) -> Product | None:
        row = await self._session.get(DbProduct, product_id)
        return None if row is None else _product(row)

    async def get_by_code(self, code: str) -> Product | None:
        row = await self._session.scalar(select(DbProduct).where(DbProduct.code == code))
        return None if row is None else _product(row)

    async def list(self) -> Sequence[Product]:
        rows = await self._session.scalars(select(DbProduct).order_by(DbProduct.code))
        return [_product(row) for row in rows]

    async def add(self, fields: ProductFields) -> Product:
        statement = insert(DbProduct).values(**asdict(fields)).returning(DbProduct)
        async with integrity_errors_as_domain(
            self._session, {}, f"product code {fields.code!r} is already taken"
        ):
            row = (await self._session.scalars(statement)).one()
        return _product(row)

    async def update(self, product_id: int, fields: ProductFields) -> Product:
        """Replace the editable fields and bump ``updated_at``.

        Raises ``NotFoundError`` for an unknown id and ``ConflictError`` if the
        new code belongs to another product.
        """
        statement = (
            update(DbProduct)
            .where(DbProduct.id == product_id)
            .values(**asdict(fields), updated_at=func.now())
            .returning(DbProduct)
            .execution_options(populate_existing=True)
        )
        async with integrity_errors_as_domain(
            self._session, {}, f"product code {fields.code!r} is already taken"
        ):
            row = await self._session.scalar(statement)
        if row is None:
            raise NotFoundError(f"product {product_id} does not exist")
        return _product(row)
