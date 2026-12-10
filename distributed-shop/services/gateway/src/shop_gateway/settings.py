from __future__ import annotations

from functools import lru_cache

from pydantic import SecretStr

from shop_common.settings import ServiceSettings


class GatewaySettings(ServiceSettings):
    service_name: str = "gateway"

    orders_url: str = "http://127.0.0.1:8001"
    inventory_url: str = "http://127.0.0.1:8002"
    payments_url: str = "http://127.0.0.1:8003"
    notifications_url: str = "http://127.0.0.1:8004"

    upstream_timeout_seconds: float = 5.0
    breaker_failure_threshold: int = 5
    breaker_reset_seconds: float = 10.0
    rate_limit_per_minute: int = 120
    max_body_bytes: int = 1_000_000

    # demo identities (a real deployment delegates to an identity provider)
    demo_customer_password: SecretStr = SecretStr("alice-pw")
    demo_admin_password: SecretStr = SecretStr("admin-pw")

    @property
    def upstreams(self) -> dict[str, tuple[str, str]]:
        """first path segment after /api  ->  (service name, base URL); services expose the same path."""
        return {
            "orders": ("orders", self.orders_url),
            "inventory": ("inventory", self.inventory_url),
            "payments": ("payments", self.payments_url),
            "timeline": ("notifications", self.notifications_url),
            "stream": ("notifications", self.notifications_url),
        }


@lru_cache
def get_settings() -> GatewaySettings:
    return GatewaySettings()
