from __future__ import annotations

from functools import lru_cache

from pydantic import AliasChoices, Field

from shop_common.settings import ServiceSettings


class NotificationsSettings(ServiceSettings):
    service_name: str = "notifications"
    database_url: str = Field(
        default="sqlite+aiosqlite:///./.data/notifications.db",
        validation_alias=AliasChoices("NOTIFICATIONS_DATABASE_URL"),
    )


@lru_cache
def get_settings() -> NotificationsSettings:
    return NotificationsSettings()
