from __future__ import annotations

from shop_common.events import ORDER_CANCELLED, ORDER_PLACED, Event
from shop_common.runtime import ServiceRuntime
from shop_inventory import service


def register(rt: ServiceRuntime) -> None:
    @rt.on(ORDER_PLACED)
    async def on_placed(event: Event) -> None:
        async with rt.once(event) as s:
            if s is not None:
                await service.reserve(s, event)

    @rt.on(ORDER_CANCELLED)
    async def on_cancelled(event: Event) -> None:
        async with rt.once(event) as s:
            if s is not None:
                await service.release(s, event)
