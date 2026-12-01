"""Fixtures for the Playwright E2E suite.

The suite runs against the compose stack with the E2E override
(``make e2e``): demo mode on, simulator at 5x speed, rate limits off and the
simulator control API published on port 8100.

Every test gets its own browser contexts (one per role), so sessions never
leak between tests. A console guard fails a test on any browser console error
or uncaught page error, which also catches Content Security Policy violations.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from playwright.sync_api import BrowserContext, ConsoleMessage, Error, Page
from tests.e2e.helpers import ACCOUNTS, unique_batch_number
from tests.e2e.pages import BatchDetailPage, BatchListPage, LoginPage, SimulatorClient

E2E_DIR = Path(__file__).parent
DEFAULT_SIMULATOR_URL = "http://localhost:8100"

NewContext = Callable[..., BrowserContext]


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--simulator-url",
        default=os.environ.get("PRESSLINE_E2E_SIMULATOR_URL", DEFAULT_SIMULATOR_URL),
        help="simulator control API of the E2E stack",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Mark every test in this directory ``e2e`` and skip them without ``--base-url``."""
    skip = pytest.mark.skip(reason="E2E tests need a running stack: pass --base-url (make e2e)")
    for item in items:
        if E2E_DIR not in item.path.parents:
            continue
        item.add_marker(pytest.mark.e2e)
        if not config.getoption("base_url"):
            item.add_marker(skip)


@pytest.fixture(scope="session", autouse=True)
def _stack_is_ready(base_url: str | None) -> None:
    """Fail fast with a clear message when the stack is not reachable."""
    if not base_url:
        return
    try:
        response = httpx.get(f"{base_url}/readyz", timeout=5.0)
    except httpx.HTTPError as exc:
        pytest.exit(f"PressLine is not reachable at {base_url}: {exc}", returncode=3)
    if response.status_code != 200:
        pytest.exit(f"{base_url}/readyz answered {response.status_code}", returncode=3)


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args: dict[str, Any]) -> dict[str, Any]:
    return {**browser_context_args, "viewport": {"width": 1440, "height": 900}}


class ConsoleGuard:
    """Collects console errors and page errors of the pages it watches."""

    def __init__(self) -> None:
        self.errors: list[str] = []
        self._allowed: list[re.Pattern[str]] = []

    def watch(self, page: Page) -> Page:
        page.on("console", self._on_console)
        page.on("pageerror", self._on_page_error)
        return page

    def allow(self, pattern: str) -> None:
        """Tolerate console errors matching ``pattern`` (for deliberate non-2xx pages)."""
        self._allowed.append(re.compile(pattern))

    def unexpected(self) -> list[str]:
        return [e for e in self.errors if not any(p.search(e) for p in self._allowed)]

    def _on_console(self, message: ConsoleMessage) -> None:
        if message.type == "error":
            self.errors.append(f"console: {message.text}")

    def _on_page_error(self, error: Error) -> None:
        self.errors.append(f"pageerror: {error.message}")


@pytest.fixture
def console_guard() -> Iterator[ConsoleGuard]:
    guard = ConsoleGuard()
    yield guard
    unexpected = guard.unexpected()
    assert not unexpected, "browser reported errors:\n" + "\n".join(unexpected)


@pytest.fixture
def login_as(new_context: NewContext, console_guard: ConsoleGuard) -> Callable[[str], Page]:
    """Return a function that opens a fresh, logged-in page for a role."""

    def _login(username: str) -> Page:
        page = console_guard.watch(new_context().new_page())
        LoginPage(page).log_in(username, ACCOUNTS[username])
        return page

    return _login


@pytest.fixture
def operator(login_as: Callable[[str], Page]) -> Page:
    return login_as("operator")


@pytest.fixture
def qa(login_as: Callable[[str], Page]) -> Page:
    return login_as("qa")


@pytest.fixture
def simulator(pytestconfig: pytest.Config) -> Iterator[SimulatorClient]:
    """Simulator control client; clears all faults afterwards so tests stay independent."""
    with SimulatorClient(pytestconfig.getoption("simulator_url")) as client:
        client.clear_faults()
        yield client
        client.clear_faults()


@pytest.fixture
def keep_press_running(operator: Page) -> Iterator[None]:
    """After the test, make sure PRESS01 has a RUNNING batch again.

    Journeys that complete batches would otherwise leave live data without a
    batch, which other tests (and a human watching the demo) rely on.
    """
    yield
    batches = BatchListPage(operator).open(state="RUNNING")
    if batches.links().count() == 0:
        detail: BatchDetailPage = batches.create(unique_batch_number("E2E-RUN"))
        detail.start()
