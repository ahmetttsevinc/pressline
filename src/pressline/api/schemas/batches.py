"""Batches, their signatures, SPC view and measurements."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from pressline.api.schemas.catalog import MachineOut, ProductOut
from pressline.api.schemas.common import ApiModel, InputModel
from pressline.api.schemas.people import UserRef
from pressline.api.schemas.records import AlarmOut
from pressline.domain.models import BatchState, Signature, SignatureMeaning, SourceKind
from pressline.services.batch_views import BatchDetail, SignatureView, SpcView


class BatchOut(ApiModel):
    """A production batch."""

    id: int
    batch_number: str
    product_id: int
    machine_id: int
    state: BatchState
    planned_quantity: int
    started_at: datetime | None
    completed_at: datetime | None
    decided_at: datetime | None
    created_by: int
    started_by: int | None
    created_at: datetime


class BatchCreateIn(InputModel):
    """A new batch in state PLANNED (number format is checked by the service)."""

    batch_number: str = Field(max_length=100)
    product_id: int
    machine_id: int
    planned_quantity: int


class SignatureIn(InputModel):
    """A batch decision with both signature components entered again (PRD 11.3)."""

    username: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=1, max_length=256)
    meaning: Literal[SignatureMeaning.RELEASED, SignatureMeaning.REJECTED]
    reason: str = Field(max_length=2000)


class SignatureOut(ApiModel):
    """An electronic signature and its signer."""

    id: int
    batch_id: int
    meaning: SignatureMeaning
    reason: str
    signed_at: datetime
    audit_log_id: int
    signer: UserRef

    @classmethod
    def of(cls, signature: Signature, signer: UserRef) -> SignatureOut:
        """Build from a signature and its signer."""
        return cls(
            id=signature.id,
            batch_id=signature.batch_id,
            meaning=signature.meaning,
            reason=signature.reason,
            signed_at=signature.signed_at,
            audit_log_id=signature.audit_log_id,
            signer=signer,
        )

    @classmethod
    def of_view(cls, view: SignatureView) -> SignatureOut:
        """Build from the batch detail's signature view."""
        signer = UserRef(
            id=view.signature.user_id,
            username=view.signer_username,
            full_name=view.signer_full_name,
        )
        return cls.of(view.signature, signer)


class BatchDetailOut(ApiModel):
    """A batch with product, machine, people, signatures and alarm history."""

    batch: BatchOut
    product: ProductOut
    machine: MachineOut
    created_by: UserRef
    started_by: UserRef | None
    signatures: list[SignatureOut]
    alarms: list[AlarmOut]
    open_high_alarm_count: int

    @classmethod
    def of(cls, detail: BatchDetail) -> BatchDetailOut:
        """Build from the service read model."""
        return cls(
            batch=BatchOut.model_validate(detail.batch),
            product=ProductOut.model_validate(detail.product),
            machine=MachineOut.model_validate(detail.machine),
            created_by=UserRef.model_validate(detail.created_by),
            started_by=UserRef.of(detail.started_by),
            signatures=[SignatureOut.of_view(view) for view in detail.signatures],
            alarms=[AlarmOut.model_validate(alarm) for alarm in detail.alarms],
            open_high_alarm_count=detail.open_high_alarm_count,
        )


class ControlLimitsOut(ApiModel):
    """X-bar / S chart limits computed from the baseline subgroups."""

    n: int
    subgroup_count: int
    center: float
    s_bar: float
    ucl_x: float
    lcl_x: float
    ucl_s: float
    lcl_s: float
    sigma_within: float
    sigma_mean: float


class CapabilityOut(ApiModel):
    """Capability (Cp, Cpk) and performance (Pp, Ppk) indices."""

    cp: float
    cpk: float
    pp: float
    ppk: float


class SubgroupOut(ApiModel):
    """Weight statistics of one subgroup (one revolution)."""

    revolution_id: int
    ts: datetime
    n: int
    mean: float
    std: float


class BaselineOut(ApiModel):
    """Progress of the SPC baseline."""

    required: int
    available: int
    complete: bool


class WeightSummaryOut(ApiModel):
    """Count, mean and sample standard deviation of all tablet weights."""

    count: int
    mean: float
    std: float


class SpcOut(ApiModel):
    """Control limits, subgroup series, capability and per-station mean main force."""

    batch_id: int
    product_id: int
    weight_lsl_mg: float
    weight_usl_mg: float
    target_weight_mg: float
    baseline: BaselineOut
    limits: ControlLimitsOut | None
    capability: CapabilityOut | None
    weight_summary: WeightSummaryOut | None
    subgroups: list[SubgroupOut]
    station_force_means: dict[int, float]
    revolution_count: int
    tablet_count: int

    @classmethod
    def of(cls, view: SpcView) -> SpcOut:
        """Build from the service read model."""
        return cls(
            batch_id=view.batch_id,
            product_id=view.product.id,
            weight_lsl_mg=view.product.weight_lsl_mg,
            weight_usl_mg=view.product.weight_usl_mg,
            target_weight_mg=view.product.target_weight_mg,
            baseline=BaselineOut(
                required=view.baseline.required,
                available=view.baseline.available,
                complete=view.baseline.complete,
            ),
            limits=ControlLimitsOut.model_validate(view.limits) if view.limits else None,
            capability=CapabilityOut.model_validate(view.capability) if view.capability else None,
            weight_summary=(
                WeightSummaryOut.model_validate(view.weight_summary)
                if view.weight_summary
                else None
            ),
            subgroups=[SubgroupOut.model_validate(subgroup) for subgroup in view.subgroups],
            station_force_means=dict(view.station_force_means),
            revolution_count=view.revolution_count,
            tablet_count=view.tablet_count,
        )


class MeasurementOut(ApiModel):
    """One tablet: one station in one revolution."""

    ts: datetime
    revolution_id: int
    station: int
    pre_force_kn: float
    main_force_kn: float
    ejection_force_n: float
    weight_mg: float
    source: SourceKind
