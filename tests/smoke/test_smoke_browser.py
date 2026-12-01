"""Browser smoke checks with the demo accounts. Read-only apart from logging in."""

from __future__ import annotations

import re

from playwright.sync_api import Page, expect

LIVE_TIMEOUT_MS = 15_000
NUMBER = re.compile(r"^-?\d+(\.\d+)?$")


def log_in_with_demo_button(page: Page, account: str) -> None:
    page.goto("/login")
    page.get_by_test_id(f"demo-login-{account}").click()
    expect(page.get_by_test_id("current-user")).to_be_visible()


def test_dashboard_receives_live_updates(demo_page: Page) -> None:
    log_in_with_demo_button(demo_page, "operator")
    revolution = demo_page.get_by_test_id("live-revolution")

    expect(demo_page.get_by_test_id("connection-status")).to_have_attribute(
        "data-state", "live", timeout=LIVE_TIMEOUT_MS
    )
    # Two consecutive changes = at least two updates over the WebSocket.
    for _ in range(2):
        seen = revolution.inner_text()
        expect(revolution).not_to_have_text(seen, timeout=LIVE_TIMEOUT_MS)


def test_released_batch_shows_capability_and_signature(demo_page: Page) -> None:
    log_in_with_demo_button(demo_page, "operator")
    demo_page.goto("/batches?state=RELEASED")
    # Newest first: the last row is the seeded historical batch.
    demo_page.get_by_test_id("batch-link").last.click()

    for key in ("cp", "cpk"):
        expect(demo_page.get_by_test_id(f"cap-value-{key}")).to_have_text(NUMBER)
    expect(demo_page.get_by_test_id("signature").first).to_be_visible()
    expect(demo_page.get_by_test_id("signature-meaning").first).to_have_text("RELEASED")


def test_qa_sees_intact_audit_chain(demo_page: Page) -> None:
    log_in_with_demo_button(demo_page, "qa")
    demo_page.goto("/audit")

    demo_page.get_by_test_id("verify-chain-button").click()

    expect(demo_page.get_by_test_id("verify-banner-text")).to_have_text(
        re.compile(r"^Chain intact: \d+ entries verified$")
    )
