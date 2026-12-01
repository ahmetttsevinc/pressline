"""Journeys 1 and 2: live data on the dashboard and fault injection."""

from __future__ import annotations

from playwright.sync_api import Page, expect
from tests.e2e.pages import AuditPage, DashboardPage, SimulatorClient

ALARM_TIMEOUT_MS = 20_000  # PRD success criterion 5


def test_operator_sees_live_data_that_changes(operator: Page) -> None:
    dashboard = DashboardPage(operator).open()

    dashboard.expect_live()
    first_revolution = dashboard.revolution.inner_text()
    expect(dashboard.revolution).not_to_have_text(first_revolution, timeout=10_000)
    assert dashboard.force_bar_count() == 36


def test_punch_wear_raises_station_deviation_alarm_that_operator_acknowledges(
    operator: Page, qa: Page, simulator: SimulatorClient
) -> None:
    dashboard = DashboardPage(operator).open()
    dashboard.expect_live()

    simulator.add_fault("punch_wear", {"station": 7})

    alarm = dashboard.open_alarm(code="STATION_DEVIATION", station=7).first
    expect(alarm).to_be_visible(timeout=ALARM_TIMEOUT_MS)
    alarm_id = alarm.get_attribute("data-alarm-id")
    assert alarm_id is not None
    # Stop the fault first, so the acknowledged alarm is not immediately re-raised.
    simulator.clear_faults()

    dashboard.acknowledge(alarm_id, "Station 7 punch inspected and replaced (E2E).")

    expect(dashboard.alarm_row(alarm_id)).to_have_count(0)
    expect(dashboard.flash).to_contain_text("STATION_DEVIATION acknowledged")
    audit = AuditPage(qa).open(entity_type="alarm", entity_id=alarm_id)
    expect(audit.rows(action="ALARM_ACKNOWLEDGED")).to_have_count(1)
