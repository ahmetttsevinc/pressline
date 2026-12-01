"""Page objects for the Playwright E2E suite.

Each class wraps one screen and exposes intent-level actions ("acknowledge
this alarm") and locators for assertions. Tests never use raw selectors:
everything goes through the ``data-testid`` attributes of the templates, so
markup and styling can change without touching the journeys.
"""

from tests.e2e.pages.audit import AuditPage
from tests.e2e.pages.batches import BatchDetailPage, BatchListPage
from tests.e2e.pages.dashboard import DashboardPage
from tests.e2e.pages.login import LoginPage
from tests.e2e.pages.simulator import SimulatorClient

__all__ = [
    "AuditPage",
    "BatchDetailPage",
    "BatchListPage",
    "DashboardPage",
    "LoginPage",
    "SimulatorClient",
]
