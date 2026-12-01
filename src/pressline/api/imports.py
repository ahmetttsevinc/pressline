"""CSV upload flow, shared by ``POST /api/v1/ingest/csv`` and the HTML batch page.

1. ``read_upload`` reads the uploaded file in chunks and stops with 413 as
   soon as it exceeds ``web.max_upload_bytes``.
2. ``import_csv`` checks role and target batch (``CsvImportService``), parses
   the file with the ``CsvAdapter`` (all-or-nothing per revolution), feeds
   every accepted revolution through the ingest pipeline into that batch, and
   records the ``CSV_IMPORTED`` audit entry with file name, SHA-256 and counts.

A file that cannot be parsed at all (not UTF-8, wrong header) is rejected
with 422 and imports nothing, so it is not audited.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Final

from fastapi import UploadFile

from pressline.adapters.csv_source import CsvAdapter, CsvImportReport
from pressline.api.problems import ContentTooLargeError
from pressline.domain.models import User
from pressline.ingest.pipeline import IngestPipeline, IngestResult, IngestStatus
from pressline.services import Services
from pressline.services.csv_imports import CsvImportSummary

READ_CHUNK_BYTES: Final = 64 * 1024
MAX_FILE_NAME_LENGTH: Final = 200
DEFAULT_FILE_NAME: Final = "upload.csv"


@dataclass(frozen=True, slots=True)
class CsvImportOutcome:
    """The parser report and the pipeline result of every parsed revolution."""

    batch_id: int
    file_name: str
    sha256: str
    size_bytes: int
    report: CsvImportReport
    results: tuple[IngestResult, ...]

    def count(self, status: IngestStatus) -> int:
        """Number of revolutions the pipeline answered with ``status``."""
        return sum(1 for result in self.results if result.status is status)


async def read_upload(upload: UploadFile, max_bytes: int) -> bytes:
    """Read ``upload`` completely, raising ``ContentTooLargeError`` beyond ``max_bytes``."""
    chunks: list[bytes] = []
    size = 0
    while chunk := await upload.read(READ_CHUNK_BYTES):
        size += len(chunk)
        if size > max_bytes:
            raise ContentTooLargeError(max_bytes)
        chunks.append(chunk)
    return b"".join(chunks)


def safe_file_name(name: str | None) -> str:
    """The base name of a client-supplied file name, shortened; never a path."""
    base = PurePosixPath((name or "").replace("\\", "/")).name.strip()
    return base[:MAX_FILE_NAME_LENGTH] or DEFAULT_FILE_NAME


async def import_csv(
    services: Services,
    pipeline: IngestPipeline,
    actor: User,
    *,
    batch_id: int,
    file_name: str | None,
    content: bytes,
    max_bytes: int,
) -> CsvImportOutcome:
    """Import ``content`` into ``batch_id`` as ``actor`` (see the module docstring)."""
    batch = await services.csv_imports.target_batch(actor, batch_id)
    adapter = CsvAdapter(content=content, max_bytes=max_bytes)
    await adapter.start()
    results = tuple(
        [
            await pipeline.process(record, batch_id=batch.id)
            async for record in adapter.revolutions()
        ]
    )
    outcome = CsvImportOutcome(
        batch_id=batch.id,
        file_name=safe_file_name(file_name),
        sha256=hashlib.sha256(content).hexdigest(),
        size_bytes=len(content),
        report=adapter.report,
        results=results,
    )
    await services.csv_imports.record_import(actor, batch.id, _summary(outcome))
    return outcome


def _summary(outcome: CsvImportOutcome) -> CsvImportSummary:
    report = outcome.report
    return CsvImportSummary(
        file_name=outcome.file_name,
        sha256=outcome.sha256,
        size_bytes=outcome.size_bytes,
        rows_total=report.rows_total,
        rows_ok=report.rows_ok,
        rows_rejected=report.rows_rejected,
        revolutions_accepted=outcome.count(IngestStatus.ACCEPTED),
        revolutions_duplicate=outcome.count(IngestStatus.DUPLICATE),
        revolutions_rejected=report.revolutions_rejected + outcome.count(IngestStatus.REJECTED),
    )
