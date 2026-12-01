"""CSV data source: historical revolutions uploaded as a file.

Format (one row per tablet, header required, column order free)::

    machine_code,revolution_id,ts,turret_speed_rpm,station,pre_force_kn,main_force_kn,ejection_force_n,weight_mg
    PRESS01,1001,2026-01-15T08:00:00+00:00,30.0,1,3.02,20.11,351.2,500.4

``ts`` is ISO 8601 with a timezone (converted to UTC). Every row is validated
with ``CsvRow``. Rows are grouped into revolutions by
``(machine_code, revolution_id)``; a revolution is all-or-nothing: if any of
its rows is invalid, or its rows disagree on timestamp or speed, or a station
repeats, the whole revolution is rejected and reported, never partially
imported. Line numbers in the report are physical line numbers of the file
(the header is line 1).
"""

from __future__ import annotations

import asyncio
import csv
import io
from collections.abc import AsyncIterator, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC
from typing import Annotated, Final

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from pressline.adapters.wire import MAX_STATIONS, MachineCode, NonNegativeFinite, PositiveFinite
from pressline.domain.models import RevolutionRecord, SourceKind, TabletMeasurement

CSV_COLUMNS: Final = (
    "machine_code",
    "revolution_id",
    "ts",
    "turret_speed_rpm",
    "station",
    "pre_force_kn",
    "main_force_kn",
    "ejection_force_n",
    "weight_mg",
)
DEFAULT_MAX_BYTES: Final = 10 * 1024 * 1024
_MAX_REASON_INPUT_CHARS = 40


class CsvImportError(ValueError):
    """The file as a whole cannot be imported (nothing was parsed)."""


class CsvTooLargeError(CsvImportError):
    """The file exceeds the configured maximum size."""


class CsvFormatError(CsvImportError):
    """The file is not UTF-8 text or its header does not match the expected columns."""


class CsvRow(BaseModel):
    """One CSV row: one tablet of one revolution."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    machine_code: MachineCode
    revolution_id: Annotated[int, Field(ge=0)]
    ts: AwareDatetime
    turret_speed_rpm: PositiveFinite
    station: Annotated[int, Field(ge=1, le=MAX_STATIONS)]
    pre_force_kn: NonNegativeFinite
    main_force_kn: NonNegativeFinite
    ejection_force_n: NonNegativeFinite
    weight_mg: PositiveFinite

    def to_measurement(self) -> TabletMeasurement:
        """The tablet values of this row."""
        return TabletMeasurement(
            station=self.station,
            pre_force_kn=self.pre_force_kn,
            main_force_kn=self.main_force_kn,
            ejection_force_n=self.ejection_force_n,
            weight_mg=self.weight_mg,
        )


@dataclass(frozen=True, slots=True)
class CsvRowError:
    """Why a line of the file was not accepted."""

    line_number: int
    reason: str


@dataclass(frozen=True, slots=True)
class RejectedRevolution:
    """A revolution that was not imported because at least one of its rows is invalid.

    ``revolution_id`` is the raw text of the column (it may itself be the problem).
    """

    machine_code: str
    revolution_id: str
    row_count: int


@dataclass(frozen=True, slots=True)
class CsvImportReport:
    """Outcome of parsing an upload.

    ``rows_ok`` counts rows of accepted revolutions; ``rows_rejected`` counts
    every other data row, including valid rows of a rejected revolution.
    ``errors`` names each offending line with its reason.
    """

    rows_ok: int
    rows_rejected: int
    revolutions_accepted: int
    errors: tuple[CsvRowError, ...]
    rejected_revolutions: tuple[RejectedRevolution, ...]

    @property
    def revolutions_rejected(self) -> int:
        """Number of revolutions not imported."""
        return len(self.rejected_revolutions)

    @property
    def rows_total(self) -> int:
        """Number of data rows in the file (blank lines and header excluded)."""
        return self.rows_ok + self.rows_rejected


@dataclass(frozen=True, slots=True)
class CsvParseResult:
    """Accepted revolutions (in order of first appearance) and the report."""

    records: tuple[RevolutionRecord, ...]
    report: CsvImportReport


@dataclass(slots=True)
class _RevolutionRows:
    """Rows collected for one ``(machine_code, revolution_id)`` key."""

    rows: list[tuple[int, CsvRow]] = field(default_factory=list)
    errors: list[CsvRowError] = field(default_factory=list)
    row_count: int = 0


def _content_size(content: bytes | str) -> int:
    return len(content.encode("utf-8")) if isinstance(content, str) else len(content)


def _check_size(content: bytes | str, max_bytes: int) -> None:
    size = _content_size(content)
    if size > max_bytes:
        raise CsvTooLargeError(f"file is {size} bytes, the maximum is {max_bytes} bytes")


def _decode(content: bytes | str) -> str:
    if isinstance(content, str):
        return content.removeprefix("﻿")
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise CsvFormatError(f"file is not UTF-8 text (byte {exc.start})") from exc


def _column_index(header: list[str]) -> dict[str, int]:
    names = [name.strip() for name in header]
    missing = [column for column in CSV_COLUMNS if column not in names]
    unknown = [name for name in names if name not in CSV_COLUMNS]
    duplicated = sorted({name for name in names if names.count(name) > 1})
    if missing or unknown or duplicated:
        problems = []
        if missing:
            problems.append(f"missing columns {missing}")
        if unknown:
            problems.append(f"unknown columns {unknown}")
        if duplicated:
            problems.append(f"duplicated columns {duplicated}")
        raise CsvFormatError(
            f"header does not match the format ({'; '.join(problems)}); "
            f"expected: {','.join(CSV_COLUMNS)}"
        )
    return {name: names.index(name) for name in CSV_COLUMNS}


def _validation_reason(error: ValidationError) -> str:
    parts = []
    for detail in error.errors():
        location = ".".join(str(part) for part in detail["loc"]) or "row"
        value = str(detail.get("input", ""))[:_MAX_REASON_INPUT_CHARS]
        parts.append(f"{location}: {detail['msg']} (got {value!r})")
    return "; ".join(parts)


def _data_rows(text: str) -> Iterator[tuple[int, list[str]]]:
    """Yield ``(line_number, cells)`` of every non-blank row, header included."""
    reader = csv.reader(io.StringIO(text, newline=""))
    try:
        for cells in reader:
            if any(cell.strip() for cell in cells):
                yield reader.line_num, [cell.strip() for cell in cells]
    except csv.Error as exc:
        raise CsvFormatError(f"line {reader.line_num}: {exc}") from exc


def _collect(text: str) -> dict[tuple[str, str], _RevolutionRows]:
    """Validate every row and group the rows by their (raw) revolution key."""
    rows = _data_rows(text)
    first = next(rows, None)
    if first is None:
        raise CsvFormatError(f"file is empty; expected the header {','.join(CSV_COLUMNS)}")
    index = _column_index(first[1])
    groups: dict[tuple[str, str], _RevolutionRows] = {}
    for line, cells in rows:
        values = {
            column: cells[position] if position < len(cells) else ""
            for column, position in index.items()
        }
        key = (values["machine_code"], values["revolution_id"])
        group = groups.setdefault(key, _RevolutionRows())
        group.row_count += 1
        if len(cells) != len(index):
            group.errors.append(
                CsvRowError(line, f"expected {len(index)} fields, got {len(cells)}")
            )
            continue
        try:
            row = CsvRow.model_validate(values)
        except ValidationError as exc:
            group.errors.append(CsvRowError(line, _validation_reason(exc)))
            continue
        group.rows.append((line, row))
    return groups


def _consistency_errors(rows: list[tuple[int, CsvRow]]) -> list[CsvRowError]:
    """Rows of one revolution must agree on timestamp and speed and not repeat a station."""
    _, first = rows[0]
    errors: list[CsvRowError] = []
    seen_stations: set[int] = set()
    for line, row in rows:
        if row.ts != first.ts:
            errors.append(
                CsvRowError(
                    line,
                    f"ts {row.ts.isoformat()} differs from {first.ts.isoformat()} "
                    "of the same revolution",
                )
            )
        elif row.turret_speed_rpm != first.turret_speed_rpm:
            errors.append(
                CsvRowError(
                    line,
                    f"turret_speed_rpm {row.turret_speed_rpm} differs from "
                    f"{first.turret_speed_rpm} of the same revolution",
                )
            )
        elif row.station in seen_stations:
            errors.append(CsvRowError(line, f"station {row.station} appears twice"))
        seen_stations.add(row.station)
    return errors


def _to_record(rows: list[tuple[int, CsvRow]]) -> RevolutionRecord:
    _, first = rows[0]
    return RevolutionRecord(
        machine_code=first.machine_code,
        revolution_id=first.revolution_id,
        ts=first.ts.astimezone(UTC),
        turret_speed_rpm=first.turret_speed_rpm,
        source=SourceKind.CSV,
        measurements=tuple(row.to_measurement() for _, row in rows),
    )


def parse_csv(content: bytes | str, *, max_bytes: int = DEFAULT_MAX_BYTES) -> CsvParseResult:
    """Parse and validate an upload; see the module docstring for the rules.

    Raises ``CsvTooLargeError`` or ``CsvFormatError`` when the file as a whole
    is unusable. Problems with individual rows end up in the report instead.
    """
    _check_size(content, max_bytes)
    groups = _collect(_decode(content))
    records: list[RevolutionRecord] = []
    errors: list[CsvRowError] = []
    rejected: list[RejectedRevolution] = []
    rows_ok = 0
    for (machine_code, revolution_id), group in groups.items():
        group_errors = group.errors or _consistency_errors(group.rows)
        if group_errors:
            errors.extend(group_errors)
            rejected.append(RejectedRevolution(machine_code, revolution_id, group.row_count))
            continue
        records.append(_to_record(group.rows))
        rows_ok += group.row_count
    rows_total = sum(group.row_count for group in groups.values())
    report = CsvImportReport(
        rows_ok=rows_ok,
        rows_rejected=rows_total - rows_ok,
        revolutions_accepted=len(records),
        errors=tuple(sorted(errors, key=lambda error: error.line_number)),
        rejected_revolutions=tuple(rejected),
    )
    return CsvParseResult(records=tuple(records), report=report)


def records_to_csv(records: Iterable[RevolutionRecord]) -> str:
    """Serialise revolutions in the import format (lossless: floats use ``repr``)."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for record in records:
        ts = record.ts.astimezone(UTC).isoformat()
        for m in record.measurements:
            writer.writerow(
                (
                    record.machine_code,
                    record.revolution_id,
                    ts,
                    repr(record.turret_speed_rpm),
                    m.station,
                    repr(m.pre_force_kn),
                    repr(m.main_force_kn),
                    repr(m.ejection_force_n),
                    repr(m.weight_mg),
                )
            )
    return buffer.getvalue()


class CsvAdapter:
    """``DataSourceAdapter`` over an uploaded CSV file.

    The size limit is checked on construction (``CsvTooLargeError``);
    ``start`` parses the file off the event loop (``CsvFormatError`` for an
    unusable file), after which ``report`` is available and ``revolutions``
    yields the accepted revolutions with source ``csv``.
    """

    def __init__(
        self, name: str = "csv", *, content: bytes | str, max_bytes: int = DEFAULT_MAX_BYTES
    ) -> None:
        _check_size(content, max_bytes)
        self.name = name
        self._content = content
        self._max_bytes = max_bytes
        self._result: CsvParseResult | None = None

    @property
    def report(self) -> CsvImportReport:
        """The parse report; only available after ``start``."""
        return self._parsed().report

    async def start(self) -> None:
        """Parse and validate the file (in a worker thread: uploads can be 10 MB)."""
        if self._result is None:
            self._result = await asyncio.to_thread(
                parse_csv, self._content, max_bytes=self._max_bytes
            )

    async def revolutions(self) -> AsyncIterator[RevolutionRecord]:
        """Yield every accepted revolution in order of first appearance in the file."""
        for record in self._parsed().records:
            yield record

    async def stop(self) -> None:
        """Nothing to release: the content lives in memory only."""

    def _parsed(self) -> CsvParseResult:
        if self._result is None:
            raise RuntimeError("CsvAdapter.start() must be awaited first")
        return self._result
