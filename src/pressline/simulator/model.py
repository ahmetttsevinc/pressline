"""Pure, deterministic model of a rotary tablet press.

The model knows nothing about time, sockets or the event loop: the caller
hands in the revolution id and timestamp, the model returns the measured
values of that revolution. All randomness comes from one private
``random.Random(seed)`` and the number of random draws per revolution does not
depend on the active faults, so the same seed and the same fault schedule
always produce byte-identical output.

Physics (illustrative values, see ``SimulatedProduct``)::

    weight[i]     = target + fill_drift + station_bias[i] + N(0, sigma_weight)
    main_force[i] = k * (weight[i] - w0) + station_force_offset[i] - punch_wear[i]
                    + N(0, sigma_main_force)
    pre_force[i]  = pre_force_ratio * main_force[i] + N(0, pre_force_ratio * sigma_main_force)
    ejection[i]   = ejection_force + sticking[i] + N(0, sigma_ejection)

Stations are numbered ``1..N`` in the public API; index ``i`` is ``station - 1``.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum

from pressline.config import SimulatedProduct
from pressline.domain.models import RevolutionRecord, SourceKind, TabletMeasurement
from pressline.simulator.faults import (
    ActiveFault,
    DataGap,
    FaultSpec,
    FaultValidationError,
    FillDrift,
    NoiseBurst,
    PunchWear,
    Sticking,
)

MIN_RPM = 10.0
MAX_RPM = 100.0
MAX_STATIONS = 100
STATION_EFFECT_LIMIT_SIGMAS = 2.0
"""Static per-station effects are drawn from a normal distribution truncated at
this many sigmas. A real press is set up so that no station is a far outlier;
without the truncation an unlucky seed could start with a station that is
already close to the STATION_DEVIATION threshold."""


class MachineState(StrEnum):
    """Machine state as published in the OPC UA ``State`` node."""

    STOPPED = "STOPPED"
    RUNNING = "RUNNING"
    FAULT = "FAULT"


class UnknownFaultError(KeyError):
    """No active fault has the requested id."""


@dataclass(frozen=True, slots=True)
class RevolutionSample:
    """Measured values of one turret revolution.

    Every tuple has one entry per station, station 1 first. ``publish`` is false
    while a ``data_gap`` fault is active: the revolution happened, but must not be
    published to consumers.
    """

    revolution_id: int
    ts: datetime
    rpm: float
    pre_force_kn: tuple[float, ...]
    main_force_kn: tuple[float, ...]
    ejection_force_n: tuple[float, ...]
    weight_mg: tuple[float, ...]
    publish: bool = True

    @property
    def station_count(self) -> int:
        """Number of stations (length of every value tuple)."""
        return len(self.main_force_kn)

    def measurements(self) -> tuple[TabletMeasurement, ...]:
        """Return the per-station values as domain ``TabletMeasurement`` objects."""
        return tuple(
            TabletMeasurement(
                station=index + 1,
                pre_force_kn=self.pre_force_kn[index],
                main_force_kn=self.main_force_kn[index],
                ejection_force_n=self.ejection_force_n[index],
                weight_mg=self.weight_mg[index],
            )
            for index in range(self.station_count)
        )

    def to_record(
        self, machine_code: str, source: SourceKind = SourceKind.OPCUA
    ) -> RevolutionRecord:
        """Convert to the domain ``RevolutionRecord`` (e.g. for seeding historical data)."""
        return RevolutionRecord(
            machine_code=machine_code,
            revolution_id=self.revolution_id,
            ts=self.ts,
            turret_speed_rpm=self.rpm,
            source=source,
            measurements=self.measurements(),
        )


def validate_rpm(rpm: float) -> float:
    """Return ``rpm`` if it lies within ``[MIN_RPM, MAX_RPM]``, else raise ``ValueError``."""
    if not MIN_RPM <= rpm <= MAX_RPM:
        raise ValueError(f"rpm must be in [{MIN_RPM}, {MAX_RPM}], got {rpm}")
    return float(rpm)


class PressModel:
    """Deterministic rotary tablet press: one call to ``next_revolution`` per turret turn."""

    def __init__(
        self,
        seed: int,
        stations: int = 36,
        rpm: float = 30.0,
        product: SimulatedProduct | None = None,
    ) -> None:
        if not 1 <= stations <= MAX_STATIONS:
            raise ValueError(f"stations must be in [1, {MAX_STATIONS}], got {stations}")
        self._rng = random.Random(seed)
        self._stations = stations
        self._rpm = validate_rpm(rpm)
        self._product = product if product is not None else SimulatedProduct()
        p = self._product
        self._station_bias_mg = tuple(
            self._station_effect(p.station_bias_sigma_mg) for _ in range(stations)
        )
        self._station_force_offset_kn = tuple(
            self._station_effect(p.station_force_offset_sigma_kn) for _ in range(stations)
        )
        self._faults: dict[int, ActiveFault] = {}
        self._next_fault_id = 1

    @property
    def stations(self) -> int:
        """Number of stations on the turret."""
        return self._stations

    @property
    def rpm(self) -> float:
        """Turret speed reported with every revolution."""
        return self._rpm

    @property
    def product(self) -> SimulatedProduct:
        """Physics parameters in use."""
        return self._product

    @property
    def active_faults(self) -> tuple[ActiveFault, ...]:
        """Currently active faults, oldest first."""
        return tuple(self._faults.values())

    def set_rpm(self, rpm: float) -> None:
        """Change the turret speed (``MIN_RPM`` to ``MAX_RPM``)."""
        self._rpm = validate_rpm(rpm)

    def add_fault(self, spec: FaultSpec) -> ActiveFault:
        """Activate ``spec`` from the next revolution on and return it with its new id.

        Raises ``FaultValidationError`` if the fault names a station that does not exist.
        """
        if isinstance(spec, PunchWear | Sticking) and spec.station > self._stations:
            raise FaultValidationError(
                f"station must be in [1, {self._stations}], got {spec.station}"
            )
        fault = ActiveFault(fault_id=self._next_fault_id, spec=spec)
        self._faults[fault.fault_id] = fault
        self._next_fault_id += 1
        return fault

    def remove_fault(self, fault_id: int) -> ActiveFault:
        """Deactivate the fault with ``fault_id``; its effect disappears immediately."""
        try:
            return self._faults.pop(fault_id)
        except KeyError:
            raise UnknownFaultError(fault_id) from None

    def clear_faults(self) -> int:
        """Deactivate all faults and return how many were active."""
        count = len(self._faults)
        self._faults.clear()
        return count

    def next_revolution(self, revolution_id: int, ts: datetime) -> RevolutionSample:
        """Produce the measured values of the next revolution.

        Active faults are applied with their progress counted from 1 for the
        first revolution after activation. Faults with a finite duration are
        removed after their last revolution.
        """
        p = self._product
        n = self._stations
        noise = self._noise_factor()
        fill_offset = self._fill_offset_mg()
        wear = self._per_station_offset(PunchWear)
        sticking = self._per_station_offset(Sticking)
        gauss = self._rng.gauss

        pre: list[float] = []
        main: list[float] = []
        ejection: list[float] = []
        weight: list[float] = []
        for i in range(n):
            w = p.target_weight_mg + fill_offset + self._station_bias_mg[i]
            w += gauss(0.0, p.sigma_weight_mg * noise)
            f = p.k_kn_per_mg * (w - p.w0_mg) + self._station_force_offset_kn[i] - wear[i]
            f += gauss(0.0, p.sigma_main_force_kn * noise)
            f = max(0.0, f)
            pf = p.pre_force_ratio * f + gauss(
                0.0, p.pre_force_ratio * p.sigma_main_force_kn * noise
            )
            e = p.ejection_force_n + sticking[i] + gauss(0.0, p.sigma_ejection_force_n * noise)
            weight.append(round(max(0.0, w), 2))
            main.append(round(f, 3))
            pre.append(round(max(0.0, pf), 3))
            ejection.append(round(max(0.0, e), 1))

        publish = not any(isinstance(f.spec, DataGap) for f in self._faults.values())
        self._advance_faults()
        return RevolutionSample(
            revolution_id=revolution_id,
            ts=ts,
            rpm=self._rpm,
            pre_force_kn=tuple(pre),
            main_force_kn=tuple(main),
            ejection_force_n=tuple(ejection),
            weight_mg=tuple(weight),
            publish=publish,
        )

    def _station_effect(self, sigma: float) -> float:
        """Draw one static station effect, clipped to ``STATION_EFFECT_LIMIT_SIGMAS``."""
        limit = STATION_EFFECT_LIMIT_SIGMAS * sigma
        return min(limit, max(-limit, self._rng.gauss(0.0, sigma)))

    def _noise_factor(self) -> float:
        """Largest active noise multiplier (1.0 without a noise burst)."""
        factors = [f.spec.factor for f in self._faults.values() if isinstance(f.spec, NoiseBurst)]
        return max(factors, default=1.0)

    def _fill_offset_mg(self) -> float:
        """Accumulated fill drift of all active ``FillDrift`` faults for this revolution."""
        return sum(
            f.spec.rate_mg_per_rev * (f.revolutions_applied + 1)
            for f in self._faults.values()
            if isinstance(f.spec, FillDrift)
        )

    def _per_station_offset(self, kind: type[PunchWear] | type[Sticking]) -> list[float]:
        """Accumulated per-station effect of all active faults of ``kind``."""
        offsets = [0.0] * self._stations
        for fault in self._faults.values():
            spec = fault.spec
            progress = fault.revolutions_applied + 1
            if isinstance(spec, PunchWear) and kind is PunchWear:
                offsets[spec.station - 1] += spec.rate_kn_per_rev * progress
            elif isinstance(spec, Sticking) and kind is Sticking:
                offsets[spec.station - 1] += spec.rate_n_per_rev * progress
        return offsets

    def _advance_faults(self) -> None:
        """Count one more revolution for every fault and drop the expired ones."""
        advanced = {
            fault_id: replace(fault, revolutions_applied=fault.revolutions_applied + 1)
            for fault_id, fault in self._faults.items()
        }
        self._faults = {fid: fault for fid, fault in advanced.items() if not fault.expired}
