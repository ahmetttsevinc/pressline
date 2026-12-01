"""Regenerate the README screenshots from a running PressLine stack.

Usage::

    uv run python scripts/take_screenshots.py [--base-url http://localhost:8000]

Logs in with the demo accounts, waits until the dashboard shows live data
and saves ``docs/img/{login,dashboard,batch-detail,audit-trail}.png`` at
1440x900. The batch detail shot uses the seeded RELEASED batch, the audit
trail shot is taken as QA after "Verify chain". Needs the stack running in
demo mode (``make up``) and Chromium for Playwright
(``uv run playwright install chromium``).
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Final

from playwright.sync_api import Page, expect, sync_playwright

OUTPUT_DIR: Final = Path(__file__).resolve().parents[1] / "docs" / "img"
VIEWPORT: Final = {"width": 1440, "height": 900}
LIVE_TIMEOUT_MS: Final = 30_000
DEMO_PASSWORDS: Final = {"operator": "operator123!", "qa": "qa123456!"}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base-url", default="http://localhost:8000", help="where the UI runs")
    parser.add_argument("--output", type=Path, default=OUTPUT_DIR, help="target directory")
    return parser.parse_args()


def log_in(page: Page, base_url: str, username: str) -> None:
    page.goto(f"{base_url}/login")
    page.get_by_test_id("login-username").fill(username)
    page.get_by_test_id("login-password").fill(DEMO_PASSWORDS[username])
    page.get_by_test_id("login-submit").click()
    expect(page.get_by_test_id("current-user")).to_be_visible()


def shoot_login(page: Page, base_url: str, output: Path) -> None:
    page.goto(f"{base_url}/login")
    page.screenshot(path=output / "login.png")


def shoot_dashboard(page: Page, base_url: str, output: Path) -> None:
    page.goto(f"{base_url}/")
    welcome = page.get_by_test_id("welcome-banner")
    if welcome.is_visible():
        page.get_by_test_id("welcome-banner-dismiss").click()
    expect(page.get_by_test_id("connection-status")).to_have_attribute(
        "data-state", "live", timeout=LIVE_TIMEOUT_MS
    )
    # Two consecutive revolutions prove the charts are fed by the live feed.
    first = page.get_by_test_id("live-revolution").inner_text()
    expect(page.get_by_test_id("live-revolution")).not_to_have_text(first, timeout=LIVE_TIMEOUT_MS)
    page.mouse.move(0, 0)
    page.screenshot(path=output / "dashboard.png")


def shoot_batch_detail(page: Page, base_url: str, output: Path) -> None:
    page.goto(f"{base_url}/batches?state=RELEASED")
    page.get_by_test_id("batch-link").first.click()
    expect(page.get_by_test_id("xbar-chart")).to_be_visible()
    page.screenshot(path=output / "batch-detail.png")


def shoot_audit_trail(page: Page, base_url: str, output: Path) -> None:
    page.goto(f"{base_url}/audit")
    page.get_by_test_id("verify-chain-button").click()
    expect(page.get_by_test_id("verify-banner")).to_be_visible()
    page.get_by_test_id("audit-payload-summary").first.click()
    page.mouse.move(0, 0)
    page.screenshot(path=output / "audit-trail.png")


def main() -> None:
    args = parse_args()
    base_url = args.base_url.rstrip("/")
    output: Path = args.output
    output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_context(viewport=VIEWPORT).new_page()
            shoot_login(page, base_url, output)
            log_in(page, base_url, "operator")
            shoot_dashboard(page, base_url, output)
            shoot_batch_detail(page, base_url, output)
            page.get_by_test_id("logout-button").click()
            log_in(page, base_url, "qa")
            shoot_audit_trail(page, base_url, output)
        finally:
            browser.close()
    for name in ("login", "dashboard", "batch-detail", "audit-trail"):
        print(f"wrote {output / f'{name}.png'}")


if __name__ == "__main__":
    main()
