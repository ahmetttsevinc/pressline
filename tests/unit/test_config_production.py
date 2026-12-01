"""Production guard of the settings."""

from __future__ import annotations

import pytest

from pressline.config import DEV_SECRET_KEY, Settings


def test_development_settings_need_no_secrets() -> None:
    Settings(env="dev").validate_for_production()


@pytest.mark.parametrize("secret_key", [DEV_SECRET_KEY, "too-short"])
def test_production_refuses_weak_secret_key(secret_key: str) -> None:
    with pytest.raises(ValueError, match="PRESSLINE_SECRET_KEY"):
        Settings(env="prod", secret_key=secret_key).validate_for_production()


def test_production_accepts_random_secret_key_without_admin_password() -> None:
    Settings(env="prod", secret_key="x" * 64, admin_password=None).validate_for_production()
