"""Audit trail page."""

from __future__ import annotations

from urllib.parse import urlencode

from playwright.sync_api import Locator, Page


class AuditPage:
    """``/audit`` (QA and admin): entries, filters and chain verification."""

    def __init__(self, page: Page) -> None:
        self.page = page
        self.verify_button: Locator = page.get_by_test_id("verify-chain-button")
        self.verify_banner: Locator = page.get_by_test_id("verify-banner")
        self.verify_text: Locator = page.get_by_test_id("verify-banner-text")

    def open(self, *, entity_type: str = "", entity_id: str = "") -> AuditPage:
        """Navigate to the audit trail, optionally filtered to one entity."""
        query = urlencode({"entity_type": entity_type, "entity_id": entity_id})
        self.page.goto(f"/audit?{query}" if entity_type or entity_id else "/audit")
        return self

    def rows(self, *, action: str) -> Locator:
        """Return the visible entries with this action."""
        return self.page.locator(f'[data-testid="audit-row"][data-action="{action}"]')

    def verify_chain(self) -> None:
        """Click "Verify chain"; the result banner replaces the placeholder."""
        self.verify_button.click()
