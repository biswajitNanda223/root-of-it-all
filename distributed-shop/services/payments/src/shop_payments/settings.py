from __future__ import annotations

from decimal import Decimal
from functools import lru_cache

from pydantic import AliasChoices, Field

from shop_common.settings import ServiceSettings


class PaymentsSettings(ServiceSettings):
    service_name: str = "payments"
    database_url: str = Field(
        default="sqlite+aiosqlite:///./.data/payments.db",
        validation_alias=AliasChoices("PAYMENTS_DATABASE_URL"),
    )
    credit_limit: Decimal = Decimal("1000")


@lru_cache
def get_settings() -> PaymentsSettings:
    return PaymentsSettings()
