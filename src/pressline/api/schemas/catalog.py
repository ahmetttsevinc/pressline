"""Machines and products (recipes)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import Field

from pressline.api.schemas.common import ApiModel, InputModel
from pressline.domain.models import ProductFields

FiniteFloat = Annotated[float, Field(allow_inf_nan=False)]


class MachineOut(ApiModel):
    """A tablet press."""

    id: int
    code: str
    name: str
    station_count: int
    last_revolution_id: int | None
    created_at: datetime


class ProductIn(InputModel):
    """Editable fields of a product. Consistency (LSL < target < USL, ...) is a domain rule."""

    code: str = Field(max_length=40)
    name: str = Field(max_length=200)
    target_weight_mg: FiniteFloat
    weight_lsl_mg: FiniteFloat
    weight_usl_mg: FiniteFloat
    main_force_min_kn: FiniteFloat
    main_force_max_kn: FiniteFloat
    ejection_force_max_n: FiniteFloat

    def to_fields(self) -> ProductFields:
        """The domain value."""
        return ProductFields(**self.model_dump())


class ProductOut(ApiModel):
    """A product with its specification and force limits."""

    id: int
    code: str
    name: str
    target_weight_mg: float
    weight_lsl_mg: float
    weight_usl_mg: float
    main_force_min_kn: float
    main_force_max_kn: float
    ejection_force_max_n: float
    created_at: datetime
    updated_at: datetime
