"""REST push results and the CSV import report."""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import Field

from pressline.adapters.csv_source import CsvImportReport
from pressline.api.schemas.common import ApiModel
from pressline.domain.models import AlarmCode
from pressline.ingest.pipeline import IngestResult, IngestStatus


class IngestResultOut(ApiModel):
    """What happened to one pushed revolution."""

    machine_code: str
    revolution_id: int
    status: IngestStatus
    duplicate: bool
    batch_id: int | None
    reason: str | None = Field(description="why the revolution was rejected")
    alarm_ids: list[int]
    alarm_codes: list[AlarmCode]

    @classmethod
    def of(cls, result: IngestResult) -> IngestResultOut:
        """Build from the pipeline result."""
        return cls(
            machine_code=result.machine_code,
            revolution_id=result.revolution_id,
            status=result.status,
            duplicate=result.status is IngestStatus.DUPLICATE,
            batch_id=result.batch_id,
            reason=result.reason,
            alarm_ids=list(result.alarm_ids),
            alarm_codes=list(result.alarm_codes),
        )


class IngestSummaryOut(ApiModel):
    """Counts per outcome."""

    accepted: int
    duplicates: int
    rejected: int

    @classmethod
    def of(cls, results: Sequence[IngestResult]) -> IngestSummaryOut:
        """Count the outcomes of ``results``."""
        statuses = [result.status for result in results]
        return cls(
            accepted=statuses.count(IngestStatus.ACCEPTED),
            duplicates=statuses.count(IngestStatus.DUPLICATE),
            rejected=statuses.count(IngestStatus.REJECTED),
        )


class IngestResponse(ApiModel):
    """Per-revolution results in request order. Duplicates and rejections are not errors."""

    summary: IngestSummaryOut
    results: list[IngestResultOut]


class CsvRowErrorOut(ApiModel):
    """A line of the file that was not imported, and why."""

    line_number: int
    reason: str


class CsvRejectedRevolutionOut(ApiModel):
    """A revolution not imported because at least one of its rows is invalid."""

    machine_code: str
    revolution_id: str
    row_count: int


class CsvReportOut(ApiModel):
    """The parser's report: row counts and every offending line."""

    rows_total: int
    rows_ok: int
    rows_rejected: int
    revolutions_accepted: int
    revolutions_rejected: int
    errors: list[CsvRowErrorOut]
    rejected_revolutions: list[CsvRejectedRevolutionOut]

    @classmethod
    def of(cls, report: CsvImportReport) -> CsvReportOut:
        """Build from the CSV adapter's report."""
        return cls(
            rows_total=report.rows_total,
            rows_ok=report.rows_ok,
            rows_rejected=report.rows_rejected,
            revolutions_accepted=report.revolutions_accepted,
            revolutions_rejected=report.revolutions_rejected,
            errors=[CsvRowErrorOut.model_validate(error) for error in report.errors],
            rejected_revolutions=[
                CsvRejectedRevolutionOut.model_validate(rejected)
                for rejected in report.rejected_revolutions
            ],
        )


class CsvImportOut(ApiModel):
    """Outcome of a CSV upload: the file, the parser report and the pipeline summary.

    ``pipeline_rejections`` lists revolutions that parsed fine but were
    rejected by the pipeline (wrong station count, unknown machine, ...).
    """

    batch_id: int
    file_name: str
    sha256: str
    size_bytes: int
    report: CsvReportOut
    pipeline: IngestSummaryOut
    pipeline_rejections: list[IngestResultOut]
