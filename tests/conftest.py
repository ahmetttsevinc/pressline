"""Fixtures shared by every test layer.

Kept deliberately small. Database fixtures live in ``tests/integration/conftest.py``.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest

from pressline.config import get_settings

os.environ.setdefault("PRESSLINE_ENV", "test")


@pytest.fixture(autouse=True)
def _fresh_settings() -> Iterator[None]:
    """Re-read settings around every test, so env changes made by a test never leak."""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
