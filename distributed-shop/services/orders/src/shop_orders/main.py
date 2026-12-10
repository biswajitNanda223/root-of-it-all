from __future__ import annotations

from fastapi import FastAPI

from shop_common.app import create_service_app
from shop_common.bus import EventBus
from shop_orders import api, handlers
from shop_orders.models import Base
from shop_orders.settings import OrdersSettings, get_settings

DESCRIPTION = """
**Orders service** - owns the order aggregate and drives its state machine
`pending -> reserved -> confirmed | cancelled` by reacting to events from inventory and payments.

State change and the event announcing it commit in one transaction (**transactional outbox**), and every handled event
is recorded in an **inbox**, so redeliveries never apply twice.
"""


def create_app(settings: OrdersSettings | None = None, *, bus: EventBus | None = None) -> FastAPI:
    return create_service_app(
        settings or get_settings(),
        title="Orders service",
        description=DESCRIPTION,
        routers=[api.router],
        metadata=[Base.metadata],
        register=handlers.register,
        bus=bus,
        tags=[{"name": "orders", "description": "Place and track orders."}],
    )


def app_factory() -> FastAPI:
    return create_app()
