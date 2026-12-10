from __future__ import annotations

from fastapi import FastAPI

from shop_common.app import create_service_app
from shop_common.bus import EventBus
from shop_common.runtime import ServiceRuntime
from shop_inventory import api, handlers, service
from shop_inventory.models import SEED, Base
from shop_inventory.settings import InventorySettings, get_settings

DESCRIPTION = """
**Inventory service** - sole owner of stock.

Reacts to `order.placed` by reserving **all-or-nothing** (a savepoint undoes partial decrements, and each decrement
is a conditional `UPDATE ... WHERE stock >= qty`, safe with several replicas), and to `order.cancelled` by releasing
exactly what was reserved (compensation).
"""


async def seed(rt: ServiceRuntime) -> None:
    async with rt.db.session() as s:
        await service.seed(s, SEED)


def create_app(
    settings: InventorySettings | None = None, *, bus: EventBus | None = None
) -> FastAPI:
    return create_service_app(
        settings or get_settings(),
        title="Inventory service",
        description=DESCRIPTION,
        routers=[api.router],
        metadata=[Base.metadata],
        register=handlers.register,
        on_start=seed,
        bus=bus,
        tags=[{"name": "inventory", "description": "Catalog and stock."}],
    )


def app_factory() -> FastAPI:
    return create_app()
