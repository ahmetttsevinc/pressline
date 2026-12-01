"""Fixtures for the smoke suite.

The smoke suite is safe to run against production, repeatedly: it injects no
faults and writes nothing except the login audit entries of the demo
accounts. Run it with ``make smoke BASE_URL=https://pressline.asevinc.com``.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Browser, Page

SMOKE_DIR = Path(__file__).parent


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Mark every test in this directory ``smoke`` and skip them without ``--base-url``."""
    skip = pytest.mark.skip(reason="smoke tests need a target: pass --base-url (make smoke)")
    for item in items:
        if SMOKE_DIR not in item.path.parents:
            continue
        item.add_marker(pytest.mark.smoke)
        if not config.getoption("base_url"):
            item.add_marker(skip)


@pytest.fixture(scope="session")
def http(base_url: str) -> Iterator[httpx.Client]:
    """Plain HTTP client for checks that need no browser."""
    with httpx.Client(base_url=base_url, timeout=10.0, follow_redirects=False) as client:
        yield client


@pytest.fixture
def demo_page(browser: Browser, base_url: str) -> Iterator[Page]:
    """A fresh browser page in its own context (no shared session)."""
    context = browser.new_context(base_url=base_url, viewport={"width": 1440, "height": 900})
    try:
        yield context.new_page()
    finally:
        context.close()
