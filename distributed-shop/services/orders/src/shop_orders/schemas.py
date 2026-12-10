from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from shop_common.events import Line
from shop_orders.models import OrderStatus

PaymentMethod = Literal["card_ok", "card_declined", "card_flaky", "card_broken"]


class OrderIn(BaseModel):
    lines: list[Line] = Field(min_length=1, max_length=20)
    payment_method: PaymentMethod = Field(
        default="card_ok",
        description="Simulated payment instrument: `card_ok`, `card_declined`, `card_flaky` (fails twice, then "
        "succeeds - retries), `card_broken` (never works - dead-letter + compensation).",
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [{"lines": [{"sku": "MUG-001", "qty": 2}], "payment_method": "card_ok"}]
        }
    )


class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    customer_id: str
    status: OrderStatus
    payment_method: str
    lines: list[dict[str, Any]]
    total: Decimal | None
    reason: str | None
    correlation_id: str
    created_at: datetime
    updated_at: datetime
