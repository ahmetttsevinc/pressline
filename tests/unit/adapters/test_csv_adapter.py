"""CSV import: row validation, all-or-nothing revolutions, the report and the size limit."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import pressline
from pressline.adapters.csv_source import (
    CSV_COLUMNS,
    CsvAdapter,
    CsvFormatError,
    CsvRowError,
    CsvTooLargeError,
    RejectedRevolution,
    parse_csv,
    records_to_csv,
)
from pressline.domain.models import RevolutionRecord, SourceKind, TabletMeasurement

HEADER = ",".join(CSV_COLUMNS)
SAMPLES = Path(pressline.__file__).parent / "web" / "static" / "samples"


def row(
    revolution_id: int = 1001,
    station: int = 1,
    *,
    weight: str = "500.5",
    ts: str = "2026-01-15T08:00:00+00:00",
    rpm: str = "30.0",
    machine: str = "PRESS01",
) -> str:
    return f"{machine},{revolution_id},{ts},{rpm},{station},3.0,20.0,350.0,{weight}"


def revolution_rows(revolution_id: int, stations: int = 3) -> list[str]:
    return [row(revolution_id, station) for station in range(1, stations + 1)]


def csv_text(*rows: str) -> str:
    return "\n".join([HEADER, *rows]) + "\n"


def test_valid_file_yields_one_record_per_revolution() -> None:
    result = parse_csv(csv_text(*revolution_rows(1001), *revolution_rows(1002)))

    assert [r.revolution_id for r in result.records] == [1001, 1002]
    first = result.records[0]
    assert first.machine_code == "PRESS01"
    assert first.source is SourceKind.CSV
    assert first.ts == datetime(2026, 1, 15, 8, tzinfo=UTC)
    assert first.measurements[0] == TabletMeasurement(1, 3.0, 20.0, 350.0, 500.5)
    assert [m.station for m in first.measurements] == [1, 2, 3]
    assert result.report.rows_ok == 6
    assert result.report.rows_rejected == 0
    assert result.report.revolutions_accepted == 2
    assert result.report.revolutions_rejected == 0
    assert result.report.errors == ()


def test_csv_import_rejects_revolution_atomically() -> None:
    bad_revolution = [
        row(1002, 1),
        row(1002, 2, weight="heavy"),
        row(1002, 3),
    ]
    content = csv_text(*revolution_rows(1001), *bad_revolution, *revolution_rows(1003))

    result = parse_csv(content)

    assert [r.revolution_id for r in result.records] == [1001, 1003], "1002 is not imported at all"
    report = result.report
    assert report.rows_ok == 6
    assert report.rows_rejected == 3, "the two valid rows of 1002 are rejected with it"
    assert report.revolutions_accepted == 2
    assert report.revolutions_rejected == 1
    assert report.rejected_revolutions == (RejectedRevolution("PRESS01", "1002", 3),)
    [error] = report.errors
    assert error.line_number == 6  # header is line 1, the bad row is the 5th data row
    assert "weight_mg" in error.reason
    assert "'heavy'" in error.reason


@pytest.mark.parametrize(
    ("bad_row", "reason"),
    [
        (row(weight="-1"), "weight_mg: Input should be greater than 0"),
        (row(weight="nan"), "weight_mg"),
        (row(ts="2026-01-15T08:00:00"), "ts: Input should have timezone info"),
        (row(rpm="0"), "turret_speed_rpm"),
        (row(station=0), "station"),
        (row(machine="PRESS 01"), "machine_code"),
        (row() + ",extra", "expected 9 fields, got 10"),
        ("PRESS01,1001,2026-01-15T08:00:00+00:00", "expected 9 fields, got 3"),
    ],
)
def test_invalid_rows_are_reported_with_line_and_reason(bad_row: str, reason: str) -> None:
    result = parse_csv(csv_text(bad_row))

    assert result.records == ()
    assert len(result.report.errors) == 1
    assert result.report.errors[0].line_number == 2
    assert reason in result.report.errors[0].reason


def test_rows_of_one_revolution_must_agree_on_timestamp_speed_and_stations() -> None:
    content = csv_text(
        row(1001, 1),
        row(1001, 2, ts="2026-01-15T08:00:01+00:00"),
        row(1002, 1),
        row(1002, 2, rpm="31.0"),
        row(1003, 1),
        row(1003, 1),
    )

    result = parse_csv(content)

    assert result.records == ()
    assert [(e.line_number, e.reason.split(" ")[0]) for e in result.report.errors] == [
        (3, "ts"),
        (5, "turret_speed_rpm"),
        (7, "station"),
    ]


def test_rows_are_grouped_by_revolution_even_when_interleaved() -> None:
    content = csv_text(row(1001, 1), row(1002, 1), row(1001, 2), row(1002, 2))

    result = parse_csv(content)

    assert [(r.revolution_id, len(r.measurements)) for r in result.records] == [
        (1001, 2),
        (1002, 2),
    ]


def test_timestamps_with_other_offsets_are_converted_to_utc() -> None:
    result = parse_csv(csv_text(row(ts="2026-01-15T09:00:00+01:00")))

    assert result.records[0].ts == datetime(2026, 1, 15, 8, tzinfo=UTC)
    assert result.records[0].ts.utcoffset() == timedelta(0)


def test_header_may_use_any_column_order_and_blank_lines_are_ignored() -> None:
    columns = list(reversed(CSV_COLUMNS))
    values = dict(zip(CSV_COLUMNS, row().split(","), strict=True))
    content = ",".join(columns) + "\n\n" + ",".join(values[c] for c in columns) + "\n\n"

    result = parse_csv(content)

    assert len(result.records) == 1
    assert result.report.rows_ok == 1


def test_utf8_bom_is_accepted() -> None:
    assert len(parse_csv(("﻿" + csv_text(row())).encode()).records) == 1


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"", "file is empty"),
        (b"\xff\xfe\x00", "not UTF-8"),
        (b"machine_code,revolution_id\n", "missing columns"),
        ((HEADER + ",colour\n").encode(), "unknown columns ['colour']"),
        ((HEADER + ",station\n").encode(), "duplicated columns ['station']"),
    ],
)
def test_unusable_files_raise_a_format_error(content: bytes, message: str) -> None:
    with pytest.raises(CsvFormatError, match=message.replace("[", r"\[")):
        parse_csv(content)


def test_size_limit_is_enforced_before_parsing() -> None:
    content = csv_text(row()).encode()

    with pytest.raises(CsvTooLargeError, match=f"{len(content)} bytes, the maximum is 10"):
        CsvAdapter("csv", content=content, max_bytes=10)
    with pytest.raises(CsvTooLargeError):
        parse_csv(content, max_bytes=10)


def test_default_size_limit_is_ten_megabytes() -> None:
    content = "x" * (10 * 1024 * 1024 + 1)

    with pytest.raises(CsvTooLargeError):
        CsvAdapter(content=content)


async def test_adapter_yields_accepted_records_and_exposes_the_report() -> None:
    adapter = CsvAdapter("upload", content=csv_text(row(1001), row(1002, weight="x")).encode())

    await adapter.start()
    records = [record async for record in adapter.revolutions()]
    await adapter.stop()

    assert [r.revolution_id for r in records] == [1001]
    assert adapter.report.errors[0].line_number == 3


async def test_report_needs_start_first() -> None:
    with pytest.raises(RuntimeError, match="start"):
        _ = CsvAdapter(content=csv_text(row())).report


def test_serializer_writes_the_documented_format() -> None:
    record = RevolutionRecord(
        machine_code="PRESS01",
        revolution_id=7,
        ts=datetime(2026, 1, 15, 8, tzinfo=UTC),
        turret_speed_rpm=30.0,
        source=SourceKind.OPCUA,
        measurements=(TabletMeasurement(1, 3.0, 20.25, 350.0, 500.1),),
    )

    assert records_to_csv([record]) == (
        f"{HEADER}\nPRESS01,7,2026-01-15T08:00:00+00:00,30.0,1,3.0,20.25,350.0,500.1\n"
    )


def test_sample_file_is_valid_and_matches_press01() -> None:
    result = parse_csv((SAMPLES / "revolutions.csv").read_bytes())

    assert result.report.errors == ()
    assert result.report.revolutions_accepted == 10
    assert {r.machine_code for r in result.records} == {"PRESS01"}
    assert {len(r.measurements) for r in result.records} == {36}
    weights = [m.weight_mg for r in result.records for m in r.measurements]
    assert min(weights) > 475
    assert max(weights) < 525


def test_error_sample_has_exactly_one_bad_row() -> None:
    result = parse_csv((SAMPLES / "revolutions_with_error.csv").read_bytes())

    assert result.report.errors == (
        CsvRowError(
            121,
            "weight_mg: Input should be a valid number, unable to parse string as a "
            "number (got 'n/a')",
        ),
    )
    assert result.report.revolutions_rejected == 1
    assert result.report.revolutions_accepted == 9
