from __future__ import annotations

from functools import lru_cache

from pydantic import AliasChoices, Field

from shop_common.settings import ServiceSettings


class OrdersSettings(ServiceSettings):
    service_name: str = "orders"
    database_url: str = Field(
        default="sqlite+aiosqlite:///./.data/orders.db",
        validation_alias=AliasChoices("ORDERS_DATABASE_URL"),
    )


@lru_cache
def get_settings() -> OrdersSettings:
    return OrdersSettings()
