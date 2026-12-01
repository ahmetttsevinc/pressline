"""CSV round trip (PRD 14.2): serialise valid revolutions, parse them back, get equal records."""

from __future__ import annotations

from datetime import UTC, datetime

from hypothesis import given
from hypothesis import strategies as st

from pressline.adapters.csv_source import parse_csv, records_to_csv
from pressline.domain.models import RevolutionRecord, SourceKind, TabletMeasurement

MACHINE_CODE_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-"

machine_codes = st.text(MACHINE_CODE_ALPHABET, min_size=1, max_size=32)
non_negative = st.floats(min_value=0.0, max_value=1e6, allow_nan=False, allow_infinity=False)
positive = st.floats(min_value=1e-6, max_value=1e6, allow_nan=False, allow_infinity=False)
timestamps = st.datetimes(
    min_value=datetime(2000, 1, 1), max_value=datetime(2100, 1, 1), timezones=st.just(UTC)
)


@st.composite
def revolutions(draw: st.DrawFn, revolution_id: int, machine_code: str) -> RevolutionRecord:
    stations = draw(st.integers(min_value=1, max_value=40))
    measurements = tuple(
        TabletMeasurement(
            station=station,
            pre_force_kn=draw(non_negative),
            main_force_kn=draw(non_negative),
            ejection_force_n=draw(non_negative),
            weight_mg=draw(positive),
        )
        for station in draw(st.permutations(range(1, stations + 1)))
    )
    return RevolutionRecord(
        machine_code=machine_code,
        revolution_id=revolution_id,
        ts=draw(timestamps),
        turret_speed_rpm=draw(positive),
        source=SourceKind.CSV,
        measurements=measurements,
    )


@st.composite
def record_lists(draw: st.DrawFn) -> list[RevolutionRecord]:
    """Revolutions of a few machines, with ids unique per machine (like real data)."""
    keys = draw(
        st.lists(
            st.tuples(machine_codes, st.integers(min_value=0, max_value=2**63 - 1)),
            max_size=6,
            unique=True,
        )
    )
    return [draw(revolutions(revolution_id, machine)) for machine, revolution_id in keys]


@given(record_lists())
def test_records_survive_a_csv_round_trip(records: list[RevolutionRecord]) -> None:
    result = parse_csv(records_to_csv(records))

    assert list(result.records) == records
    assert result.report.errors == ()
    assert result.report.rows_ok == sum(len(r.measurements) for r in records)
