"""Batch list and batch detail pages."""

from __future__ import annotations

import time
from typing import Any

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Locator, Page, expect


class BatchListPage:
    """``/batches``: state filter, batch table and the "New batch" form."""

    def __init__(self, page: Page) -> None:
        self.page = page

    def open(self, *, state: str = "") -> BatchListPage:
        """Navigate to the list, optionally filtered by state."""
        self.page.goto(f"/batches?state={state}" if state else "/batches")
        return self

    def links(self) -> Locator:
        """Return the batch links of the visible rows (newest first)."""
        return self.page.get_by_test_id("batch-link")

    def create(self, batch_number: str, *, quantity: int = 100_000) -> BatchDetailPage:
        """Plan a batch for the first product on the first machine and open it."""
        self.open()
        form = self.page.get_by_test_id("new-batch-form")
        form.get_by_test_id("new-batch-number").fill(batch_number)
        form.get_by_test_id("new-batch-quantity").fill(str(quantity))
        form.get_by_test_id("new-batch-submit").click()
        detail = BatchDetailPage(self.page)
        expect(detail.title).to_have_text(batch_number)
        return detail


class BatchDetailPage:
    """``/batches/{id}``: state actions, SPC charts, alarms, signatures, CSV import."""

    def __init__(self, page: Page) -> None:
        self.page = page
        self.title: Locator = page.get_by_test_id("batch-title")
        self.state: Locator = page.locator("h1").get_by_test_id("batch-state")
        self.xbar_chart: Locator = page.get_by_test_id("xbar-chart")
        self.s_chart: Locator = page.get_by_test_id("s-chart")
        self.sign_card: Locator = page.get_by_test_id("sign-card")
        self.sign_error: Locator = page.get_by_test_id("sign-error")
        self.sign_unavailable: Locator = page.get_by_test_id("sign-unavailable")
        self.signatures: Locator = page.get_by_test_id("signature")
        self.flash: Locator = page.get_by_test_id("flash-message")
        self.csv_report: Locator = page.get_by_test_id("csv-report")
        self.dialog: Locator = page.get_by_test_id("ack-dialog")

    def open(self, batch_id: str) -> BatchDetailPage:
        """Navigate to a batch by id."""
        self.page.goto(f"/batches/{batch_id}")
        return self

    def batch_id(self) -> str:
        """Return the id of the displayed batch, taken from the URL."""
        return self.page.url.rstrip("/").rsplit("/", 1)[-1].split("?", 1)[0]

    def start(self) -> None:
        """Start the batch (operator)."""
        self.page.get_by_test_id("batch-start-button").click()
        expect(self.state).to_have_attribute("data-state", "RUNNING")

    def complete(self) -> None:
        """Complete the batch (operator)."""
        self.page.get_by_test_id("batch-complete-button").click()
        expect(self.state).to_have_attribute("data-state", "COMPLETED")

    def wait_for_control_charts(self, *, timeout_s: float = 60.0) -> None:
        """Reload until the SPC baseline is complete and both charts are drawn.

        The detail page is server rendered, so the charts only appear on a
        fresh render. Each attempt waits with Playwright's own auto-waiting.
        """
        deadline = time.monotonic() + timeout_s
        while True:
            try:
                self.xbar_chart.wait_for(state="visible", timeout=3_000)
                break
            except PlaywrightError:
                if time.monotonic() > deadline:
                    raise
                self.page.reload()
        expect(self.s_chart).to_be_visible()

    def acknowledge_open_alarms(self, comment: str) -> None:
        """Acknowledge every open alarm of the batch (release is blocked by open HIGH ones)."""
        buttons = self.page.get_by_test_id("batch-alarms").get_by_test_id("alarm-ack-button")
        while buttons.count() > 0:
            alarm_id = buttons.first.get_attribute("data-alarm-id")
            buttons.first.click()
            expect(self.dialog).to_be_visible()
            self.dialog.get_by_test_id("ack-comment").fill(comment)
            self.dialog.get_by_test_id("ack-submit").click()
            expect(self.dialog).to_be_hidden()
            self.page.reload()
            expect(
                self.page.locator(f'[data-testid="batch-alarm-row"][data-alarm-id="{alarm_id}"]')
            ).to_have_attribute("data-state", "ACKNOWLEDGED")

    def sign(self, *, meaning: str, reason: str, username: str, password: str) -> None:
        """Fill and submit the "Sign decision" form (QA)."""
        form = self.page.get_by_test_id("sign-form")
        form.get_by_test_id(f"sign-meaning-{meaning.lower()}").check()
        form.get_by_test_id("sign-reason").fill(reason)
        form.get_by_test_id("sign-username").fill(username)
        form.get_by_test_id("sign-password").fill(password)
        form.get_by_test_id("sign-submit").click()

    def import_csv(self, file_name: str, content: bytes) -> None:
        """Upload a CSV file through the "Import historical data" form."""
        self.page.get_by_test_id("csv-file").set_input_files(
            {"name": file_name, "mimeType": "text/csv", "buffer": content}
        )
        self.page.get_by_test_id("csv-submit").click()

    def csrf_token(self) -> str:
        """Return the CSRF token embedded in the page's forms."""
        token = self.page.locator('input[name="csrf_token"]').first.input_value()
        return str(token)

    def post_form(self, path: str, form: dict[str, Any]) -> int:
        """POST a form with this session's cookies and CSRF token; return the status."""
        response = self.page.request.post(path, form={**form, "csrf_token": self.csrf_token()})
        return response.status
