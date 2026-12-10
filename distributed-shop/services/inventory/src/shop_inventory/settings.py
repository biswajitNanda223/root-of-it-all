from __future__ import annotations

from functools import lru_cache

from pydantic import AliasChoices, Field

from shop_common.settings import ServiceSettings


class InventorySettings(ServiceSettings):
    service_name: str = "inventory"
    database_url: str = Field(
        default="sqlite+aiosqlite:///./.data/inventory.db",
        validation_alias=AliasChoices("INVENTORY_DATABASE_URL"),
    )


@lru_cache
def get_settings() -> InventorySettings:
    return InventorySettings()
