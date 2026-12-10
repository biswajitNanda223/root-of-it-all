from __future__ import annotations

import logging
from typing import Any

from shop_common.events import REGISTRY, Event
from shop_common.runtime import ServiceRuntime
from shop_notifications.broadcast import Broadcaster
from shop_notifications.models import TimelineEntry

log = logging.getLogger(__name__)

SUMMARIES = {
    "order.placed": "Order placed",
    "inventory.reserved": "Stock reserved ({total})",
    "inventory.rejected": "Stock could not be reserved ({reason})",
    "inventory.released": "Reserved stock returned to inventory",
    "payment.succeeded": "Payment of {amount} succeeded",
    "payment.failed": "Payment failed ({reason})",
    "order.confirmed": "Order confirmed",
    "order.cancelled": "Order cancelled ({reason})",
}
CUSTOMER_FACING = {"order.confirmed", "order.cancelled"}


def summarize(event: Event) -> str:
    return SUMMARIES.get(event.type, event.type).format(
        **{**event.data, "total": event.data.get("total", "")}
    )


def entry_view(e: TimelineEntry) -> dict[str, Any]:
    return {
        "id": e.id,
        "order_id": e.order_id,
        "customer_id": e.customer_id,
        "type": e.type,
        "producer": e.producer,
        "summary": e.summary,
        "correlation_id": e.correlation_id,
        "causation_id": e.causation_id,
        "event_id": e.event_id,
        "occurred_at": e.occurred_at.isoformat(),
    }


def register(rt: ServiceRuntime, broadcaster: Broadcaster) -> None:
    async def record(event: Event) -> None:
        async with rt.once(event) as s:
            if s is None:
                return
            entry = TimelineEntry(
                event_id=event.id,
                order_id=str(event.data["order_id"]),
                customer_id=event.data.get("customer_id"),
                type=event.type,
                producer=event.producer,
                correlation_id=event.correlation_id,
                causation_id=event.causation_id,
                summary=summarize(event),
                data=event.data,
                occurred_at=event.ts,
            )
            s.add(entry)
            await s.flush()
            view = entry_view(entry)
        broadcaster.publish(view)  # after commit: clients never see an entry that was rolled back
        if event.type in CUSTOMER_FACING:
            log.info("EMAIL to customer of order %s: %s", event.data["order_id"], view["summary"])

    for event_type in REGISTRY:  # a read model listens to every event in the system
        rt.on(event_type)(record)
