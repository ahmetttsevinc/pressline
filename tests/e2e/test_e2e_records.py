"""Journeys 5 and 6: audit chain verification and CSV import."""

from __future__ import annotations

import csv
import io
import re
import time
from pathlib import Path

from playwright.sync_api import Page, expect
from tests.e2e.helpers import unique_batch_number
from tests.e2e.pages import AuditPage, BatchListPage

SAMPLE_CSV = (
    Path(__file__).parents[2]
    / "src"
    / "pressline"
    / "web"
    / "static"
    / "samples"
    / "revolutions.csv"
)
BAD_LINE = 50  # physical line number, the header is line 1


def csv_with_one_bad_row() -> bytes:
    """Return the sample file with fresh revolution ids and one invalid weight.

    A revolution id can be imported only once per machine, so every run uses
    new ids (seconds since the epoch times 10, below the simulator's live ids).
    """
    rows = list(csv.DictReader(io.StringIO(SAMPLE_CSV.read_text(encoding="utf-8"))))
    first_id = int(rows[0]["revolution_id"])
    base = int(time.time()) * 10
    for row in rows:
        row["revolution_id"] = str(base + int(row["revolution_id"]) - first_id)
    rows[BAD_LINE - 2]["weight_mg"] = "n/a"
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue().encode()


def test_qa_verifies_audit_chain_intact(qa: Page) -> None:
    audit = AuditPage(qa).open()

    audit.verify_chain()

    expect(audit.verify_banner).to_have_attribute("data-ok", "true")
    expect(audit.verify_text).to_have_text(re.compile(r"^Chain intact: \d+ entries verified$"))


def test_csv_import_reports_rejected_line(operator: Page) -> None:
    batch = BatchListPage(operator).create(unique_batch_number("E2E-CSV"))

    batch.import_csv("history.csv", csv_with_one_bad_row())

    expect(batch.csv_report).to_be_visible()
    expect(batch.csv_report.get_by_test_id("csv-rows-ok")).to_have_text("324")
    expect(batch.csv_report.get_by_test_id("csv-rows-rejected")).to_have_text("36")
    bad_row = batch.csv_report.locator(f'[data-testid="csv-error-row"][data-line="{BAD_LINE}"]')
    expect(bad_row).to_have_count(1)
    expect(bad_row.get_by_test_id("csv-error-reason")).to_contain_text("weight_mg")
