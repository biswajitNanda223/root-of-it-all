from __future__ import annotations

from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEV_SECRET = "dev-only-secret-change-me-0123456789abcdef"  # noqa: S105


class ServiceSettings(BaseSettings):
    """12-factor settings shared by every service. Env prefix `SHOP_`; services add their own fields."""

    # populate_by_name: services alias their database URL env var (ORDERS_DATABASE_URL, ...)
    # and tests pass it by field name
    model_config = SettingsConfigDict(
        env_prefix="SHOP_", env_file=".env", extra="ignore", populate_by_name=True
    )

    service_name: str = "service"
    environment: Literal["development", "test", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_json: bool = False

    redis_url: str = "redis://localhost:6379/0"
    database_url: str = "sqlite+aiosqlite:///./.data/service.db"
    jwt_secret: SecretStr = SecretStr(_DEV_SECRET)

    stream_key: str = "shop:events"
    outbox_poll_ms: int = 100
    bus_max_deliveries: int = 5
    bus_retry_delay_ms: int = 500
    bus_block_ms: int = 500

    def check_production(self) -> None:
        if self.environment == "production" and self.jwt_secret.get_secret_value() == _DEV_SECRET:
            raise ValueError("SHOP_JWT_SECRET must be set in production")
