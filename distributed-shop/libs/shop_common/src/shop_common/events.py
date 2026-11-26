"""The event contract: one envelope, typed payloads, a registry.

Events are facts in the past tense ("order.placed"). Every event carries:
  * `id`             - unique, used by consumers for idempotency (inbox)
  * `correlation_id` - the whole business transaction (== the originating HTTP request id)
  * `causation_id`   - the event that directly caused this one (builds the causal chain)
"""

from __future__ import annotations

import builtins
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, ClassVar, TypeVar

from pydantic import BaseModel, ConfigDict, Field

ORDER_PLACED = "order.placed"
ORDER_CONFIRMED = "order.confirmed"
ORDER_CANCELLED = "order.cancelled"
INVENTORY_RESERVED = "inventory.reserved"
INVENTORY_REJECTED = "inventory.rejected"
INVENTORY_RELEASED = "inventory.released"
PAYMENT_SUCCEEDED = "payment.succeeded"
PAYMENT_FAILED = "payment.failed"


class Line(BaseModel):
    sku: str
    qty: int = Field(ge=1)


class PricedLine(Line):
    unit_price: Decimal


class _Payload(BaseModel):
    model_config = ConfigDict(frozen=True)
    TYPE: ClassVar[str]


class OrderPlaced(_Payload):
    TYPE: ClassVar[str] = ORDER_PLACED
    order_id: str
    customer_id: str
    payment_method: str
    lines: list[Line]


class InventoryReserved(_Payload):
    TYPE: ClassVar[str] = INVENTORY_RESERVED
    order_id: str
    customer_id: str
    payment_method: str
    total: Decimal
    lines: list[PricedLine]


class InventoryRejected(_Payload):
    TYPE: ClassVar[str] = INVENTORY_REJECTED
    order_id: str
    reason: str


class InventoryReleased(_Payload):
    TYPE: ClassVar[str] = INVENTORY_RELEASED
    order_id: str


class PaymentSucceeded(_Payload):
    TYPE: ClassVar[str] = PAYMENT_SUCCEEDED
    order_id: str
    payment_id: str
    amount: Decimal


class PaymentFailed(_Payload):
    TYPE: ClassVar[str] = PAYMENT_FAILED
    order_id: str
    reason: str


class OrderConfirmed(_Payload):
    TYPE: ClassVar[str] = ORDER_CONFIRMED
    order_id: str


class OrderCancelled(_Payload):
    TYPE: ClassVar[str] = ORDER_CANCELLED
    order_id: str
    reason: str


REGISTRY: dict[str, type[_Payload]] = {
    p.TYPE: p
    for p in (
        OrderPlaced,
        InventoryReserved,
        InventoryRejected,
        InventoryReleased,
        PaymentSucceeded,
        PaymentFailed,
        OrderConfirmed,
        OrderCancelled,
    )
}


T = TypeVar("T", bound=_Payload)


class Event(BaseModel):
    """The envelope that travels over the bus."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    type: str
    ts: datetime = Field(default_factory=lambda: datetime.now(UTC))
    producer: str
    correlation_id: str
    causation_id: str | None = None
    data: dict[str, Any]

    @classmethod
    def of(
        cls,
        payload: _Payload,
        *,
        producer: str,
        correlation_id: str,
        causation_id: str | None = None,
    ) -> Event:
        return cls(
            type=payload.TYPE,
            producer=producer,
            correlation_id=correlation_id,
            causation_id=causation_id,
            data=payload.model_dump(mode="json"),
        )

    def payload(self, model: builtins.type[T]) -> T:  # `type` is shadowed by the field above
        """Parse `data` into its typed payload (raises if the contract is violated)."""
        if self.type != model.TYPE:
            raise ValueError(f"event is {self.type}, not {model.TYPE}")
        return model.model_validate(self.data)

    def follow_up(self, payload: _Payload, *, producer: str) -> Event:
        """Build the next event of the same business transaction, caused by this one."""
        return Event.of(
            payload, producer=producer, correlation_id=self.correlation_id, causation_id=self.id
        )
