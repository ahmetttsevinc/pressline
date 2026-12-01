"""Small helpers shared by the E2E journeys."""

from __future__ import annotations

import os

# Demo credentials of the local stack (see README). Never production secrets.
ACCOUNTS: dict[str, str] = {
    "operator": "operator123!",
    "qa": "qa123456!",
}


def unique_batch_number(prefix: str) -> str:
    """Return a batch number that is unique per test (batch numbers are unique)."""
    return f"{prefix}-{os.getpid()}-{int.from_bytes(os.urandom(3), 'big'):08d}"
