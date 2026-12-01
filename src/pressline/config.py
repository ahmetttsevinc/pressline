"""Application configuration.

Precedence (highest first): constructor arguments, environment variables with
prefix ``PRESSLINE_`` (nested delimiter ``__``), the YAML file named by
``PRESSLINE_CONFIG_FILE`` (default ``config/pressline.yaml``), field defaults.

Example: ``PRESSLINE_DATABASE__URL=postgresql+asyncpg://...`` overrides
``database.url`` from the YAML file.
"""

from __future__ import annotations

import os
from functools import lru_cache
from typing import Any, Literal

from pydantic import BaseModel, Field
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

DEFAULT_CONFIG_FILE = "config/pressline.yaml"
DEV_SECRET_KEY = "dev-only-secret-key-change-me"  # noqa: S105 - documented development default


class DatabaseSettings(BaseModel):
    """PostgreSQL / TimescaleDB connection and data lifecycle."""

    url: str = "postgresql+asyncpg://pressline:pressline@localhost:5432/pressline"
    pool_size: int = 5
    measurements_retention_days: int | None = 7
    """Drop measurement chunks older than this. ``None`` disables the retention policy."""
    measurements_compress_after_days: int | None = 1
    """Compress measurement chunks older than this. ``None`` disables compression."""


class SimulatedProduct(BaseModel):
    """Physics parameters of the simulated product. Illustrative values only."""

    target_weight_mg: float = 500.0
    sigma_weight_mg: float = 2.0
    station_bias_sigma_mg: float = 1.0
    k_kn_per_mg: float = 0.1
    """Slope of main force over weight at constant punch gap."""
    w0_mg: float = 300.0
    """Weight at which the linear force model crosses zero."""
    station_force_offset_sigma_kn: float = 0.15
    sigma_main_force_kn: float = 0.2
    pre_force_ratio: float = 0.15
    """Pre-compression force as a fraction of main force."""
    ejection_force_n: float = 350.0
    sigma_ejection_force_n: float = 15.0


class SimulatorSettings(BaseModel):
    """The simulated press, its OPC UA server and its control API."""

    seed: int = 42
    machine_code: str = "PRESS01"
    stations: int = 36
    rpm: float = Field(default=30.0, ge=10.0, le=100.0)
    speed_factor: float = Field(default=1.0, gt=0.0)
    """Shortens the revolution period (E2E uses 5.0). Reported rpm is unchanged."""
    autostart: bool = True
    start_revolution_id: int | None = None
    """First revolution id. ``None`` derives it from the wall clock so that ids
    keep increasing across simulator restarts (see ADR 0009)."""
    opcua_endpoint: str = "opc.tcp://0.0.0.0:4840/pressline/"
    opcua_namespace: str = "urn:pressline:simulator"
    control_host: str = "0.0.0.0"  # noqa: S104 - reachable on the compose network only
    control_port: int = 8100
    product: SimulatedProduct = SimulatedProduct()


class AdapterConfig(BaseModel):
    """One long-running data source started by the ingest service."""

    type: str
    """Entry point name in the ``pressline.adapters`` group."""
    name: str
    enabled: bool = True
    options: dict[str, Any] = Field(default_factory=dict)


class SpcSettings(BaseModel):
    """Statistical process control parameters."""

    baseline_subgroups: int = Field(default=25, ge=2)
    station_window: int = Field(default=10, ge=1)
    station_threshold_pct: float = Field(default=5.0, gt=0.0)
    chart_points: int = Field(default=300, ge=10)
    """Maximum number of subgroups returned for control charts."""


class IngestSettings(BaseModel):
    """Ingest pipeline behaviour."""

    max_gap_revolutions: int = Field(default=1000, ge=1)
    """A jump larger than this is a counter discontinuity (source restart), not a data gap."""


class RateLimitSettings(BaseModel):
    """Per client IP limits, requests per minute. In-memory, single instance only."""

    enabled: bool = True
    login_per_minute: int = 10
    demo_faults_per_minute: int = 6
    csv_upload_per_minute: int = 3
    signatures_per_minute: int = 10


class WebSettings(BaseModel):
    """Web application behaviour."""

    session_max_age_seconds: int = 8 * 3600
    session_cookie_secure: bool = False
    max_upload_bytes: int = 10 * 1024 * 1024
    simulator_control_url: str = "http://simulator:8100"
    websocket_heartbeat_seconds: float = 15.0
    display_timezone: str = "Europe/Berlin"
    rate_limits: RateLimitSettings = RateLimitSettings()


class ResetSettings(BaseModel):
    """Nightly demo reset (production demo environment only)."""

    hour: int = Field(default=3, ge=0, le=23)
    timezone: str = "Europe/Berlin"


class Settings(BaseSettings):
    """Root settings object. Obtain it through ``get_settings()``."""

    model_config = SettingsConfigDict(
        env_prefix="PRESSLINE_",
        env_nested_delimiter="__",
        env_parse_none_str="null",
        extra="ignore",
    )

    env: Literal["dev", "test", "prod"] = "dev"
    demo_mode: bool = False
    log_level: str = "INFO"
    log_json: bool = True
    secret_key: str = DEV_SECRET_KEY
    admin_password: str | None = None
    """Admin password used by the seed in production. Never shown in the UI."""
    public_url: str = "http://localhost:8000"
    git_repo_url: str = ""
    version: str = "0.0.0-dev"
    git_sha: str = "unknown"
    built_at: str = "unknown"

    database: DatabaseSettings = DatabaseSettings()
    simulator: SimulatorSettings = SimulatorSettings()
    adapters: list[AdapterConfig] = Field(default_factory=list)
    spc: SpcSettings = SpcSettings()
    ingest: IngestSettings = IngestSettings()
    web: WebSettings = WebSettings()
    reset: ResetSettings = ResetSettings()

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Insert the YAML file below environment variables."""
        yaml_file = os.environ.get("PRESSLINE_CONFIG_FILE", DEFAULT_CONFIG_FILE)
        yaml_source = YamlConfigSettingsSource(settings_cls, yaml_file=yaml_file)
        return (init_settings, env_settings, yaml_source)

    def validate_for_production(self) -> None:
        """Refuse to serve the web app in production with the development secret key.

        Called by the web app, the only process that signs sessions. The admin
        password is checked by the seed, the only process that uses it
        (``pressline.seed.admin_password``), so simulator and ingest containers
        never receive either secret.
        """
        if self.env != "prod":
            return
        if self.secret_key == DEV_SECRET_KEY or len(self.secret_key) < 32:
            raise ValueError("PRESSLINE_SECRET_KEY must be set to a random value (>= 32 chars)")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings (loaded once)."""
    return Settings()
