"""Login page."""

from __future__ import annotations

from playwright.sync_api import Locator, Page, expect


class LoginPage:
    """``/login``: credentials form and, in demo mode, one-click demo logins."""

    def __init__(self, page: Page) -> None:
        self.page = page
        self.error: Locator = page.get_by_test_id("login-error")
        self.current_user: Locator = page.get_by_test_id("current-user")
        self.current_role: Locator = page.get_by_test_id("current-role")

    def open(self) -> LoginPage:
        """Navigate to the login page."""
        self.page.goto("/login")
        return self

    def log_in(self, username: str, password: str) -> None:
        """Log in with a username and password and wait for the session header."""
        self.open()
        self.page.get_by_test_id("login-username").fill(username)
        self.page.get_by_test_id("login-password").fill(password)
        self.page.get_by_test_id("login-submit").click()
        expect(self.current_user).to_be_visible()

    def log_in_as_demo(self, account: str) -> None:
        """Use the demo box button (``operator`` or ``qa``); demo mode only."""
        self.open()
        self.page.get_by_test_id(f"demo-login-{account}").click()
        expect(self.current_user).to_be_visible()
