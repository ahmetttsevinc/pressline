"""Live dashboard."""

from __future__ import annotations

from playwright.sync_api import Locator, Page, expect

LIVE_TIMEOUT_MS = 20_000


class DashboardPage:
    """``/``: KPI tiles, live charts fed by the WebSocket and the open alarm list."""

    def __init__(self, page: Page) -> None:
        self.page = page
        self.connection: Locator = page.get_by_test_id("connection-status")
        self.revolution: Locator = page.get_by_test_id("live-revolution")
        self.mean_weight: Locator = page.get_by_test_id("live-mean-weight")
        self.force_chart: Locator = page.get_by_test_id("force-chart")
        self.open_alarm_list: Locator = page.get_by_test_id("open-alarm-list")
        self.dialog: Locator = page.get_by_test_id("ack-dialog")
        self.flash: Locator = page.get_by_test_id("flash-message")

    def open(self) -> DashboardPage:
        """Navigate to the dashboard and dismiss the first-visit banner if shown."""
        self.page.goto("/")
        banner_dismiss = self.page.get_by_test_id("welcome-banner-dismiss")
        if banner_dismiss.is_visible():
            banner_dismiss.click()
        return self

    def expect_live(self) -> None:
        """Wait until the WebSocket connection reports live data."""
        expect(self.connection).to_have_attribute("data-state", "live", timeout=LIVE_TIMEOUT_MS)

    def force_bar_count(self) -> int:
        """Return the number of bars in the main force chart (one per station)."""
        count: int = self.force_chart.evaluate(
            "canvas => Chart.getChart(canvas).data.datasets[0].data.length"
        )
        return count

    def open_alarm(self, *, code: str, station: int | None = None) -> Locator:
        """Return the open alarm row(s) with this code (and station)."""
        selector = f'[data-testid="alarm-row"][data-alarm-code="{code}"]'
        if station is not None:
            selector += f'[data-station="{station}"]'
        return self.open_alarm_list.locator(selector)

    def alarm_row(self, alarm_id: str) -> Locator:
        """Return the open alarm row with this id (absent once acknowledged)."""
        return self.open_alarm_list.locator(
            f'[data-testid="alarm-row"][data-alarm-id="{alarm_id}"]'
        )

    def acknowledge(self, alarm_id: str, comment: str) -> None:
        """Acknowledge one alarm through the modal dialog."""
        self.alarm_row(alarm_id).get_by_test_id("alarm-ack-button").click()
        expect(self.dialog).to_be_visible()
        self.dialog.get_by_test_id("ack-comment").fill(comment)
        self.dialog.get_by_test_id("ack-submit").click()
        expect(self.dialog).to_be_hidden()
