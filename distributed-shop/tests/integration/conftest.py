"""A whole cluster in one event loop: five real FastAPI apps, one in-memory bus, in-process HTTP.

The gateway talks to the services through the REAL proxy code over an in-process ASGI transport, so these tests
cover auth, routing, outbox -> bus -> inbox, sagas and compensation without any sockets or sleeps-for-luck.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from shop_common.bus import InMemoryBus
from shop_common.testing import eventually
from shop_gateway.main import create_app as create_gateway
from shop_gateway.ratelimit import NoLimiter
from shop_gateway.settings import GatewaySettings
from shop_inventory.main import create_app as create_inventory
from shop_inventory.settings import InventorySettings
from shop_notifications.main import create_app as create_notifications
from shop_notifications.settings import NotificationsSettings
from shop_orders.main import create_app as create_orders
from shop_orders.settings import OrdersSettings
from shop_payments.main import create_app as create_payments
from shop_payments.provider import SimulatedProvider
from shop_payments.settings import PaymentsSettings

SECRET = "t" * 40


class FakeRedis:
    async def ping(self) -> bool:
        return True

    async def aclose(self) -> None:
        return None


class AppRouter(httpx.AsyncBaseTransport):
    """Routes `http://<service>/...` to the matching in-process ASGI app."""

    def __init__(self, apps: dict[str, FastAPI]) -> None:
        self._t = {name: httpx.ASGITransport(app=app) for name, app in apps.items()}

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await self._t[request.url.host].handle_async_request(request)


@dataclass
class Cluster:
    bus: InMemoryBus
    gateway: httpx.AsyncClient
    provider: SimulatedProvider
    apps: dict[str, FastAPI]
    tokens: dict[str, str] = field(default_factory=dict)

    # ------------------------------------------------------------------------------- helpers
    async def login(self, user: str = "alice") -> dict[str, str]:
        if user not in self.tokens:
            pw = "admin-pw" if user == "admin" else "alice-pw"
            r = await self.gateway.post("/auth/token", data={"username": user, "password": pw})
            assert r.status_code == 200, r.text
            self.tokens[user] = r.json()["access_token"]
        return {"Authorization": f"Bearer {self.tokens[user]}"}

    async def place(
        self,
        lines: list[tuple[str, int]],
        *,
        method: str = "card_ok",
        user: str = "alice",
        **headers: str,
    ) -> httpx.Response:
        body = {"lines": [{"sku": s, "qty": q} for s, q in lines], "payment_method": method}
        return await self.gateway.post(
            "/api/orders", json=body, headers={**await self.login(user), **headers}
        )

    async def order(self, order_id: str, user: str = "alice") -> dict[str, Any]:
        r = await self.gateway.get(f"/api/orders/{order_id}", headers=await self.login(user))
        assert r.status_code == 200, r.text
        return r.json()  # type: ignore[no-any-return]

    async def settled(
        self, order_id: str, user: str = "alice", timeout: float = 8.0
    ) -> dict[str, Any]:
        """Wait until the saga reached a terminal state (confirmed / cancelled) and return the order."""

        async def done() -> bool:
            return (await self.order(order_id, user))["status"] in {"confirmed", "cancelled"}

        await eventually(done, timeout=timeout, message=f"order {order_id} did not settle")
        return await self.order(order_id, user)

    async def stock(self, sku: str) -> int:
        r = await self.gateway.get(f"/api/inventory/{sku}", headers=await self.login())
        return int(r.json()["stock"])

    async def timeline(self, order_id: str, user: str = "alice") -> list[str]:
        r = await self.gateway.get(f"/api/timeline/{order_id}", headers=await self.login(user))
        assert r.status_code == 200, r.text
        return [e["type"] for e in r.json()["events"]]

    async def _unpublished(self) -> int:
        from sqlalchemy import func, select

        from shop_common.messaging import OutboxRow

        total = 0
        for app in self.apps.values():
            async with app.state.runtime.db.session() as s:
                count = await s.scalar(
                    select(func.count())
                    .select_from(OutboxRow)
                    .where(OutboxRow.published_at.is_(None))
                )
                total += count or 0
        return total

    async def quiesce(self) -> None:
        """Wait until the whole system is idle: every outbox published AND every consumer group drained,
        observed three times in a row (a handler may still be about to enqueue a follow-up event)."""
        stable = 0

        async def idle() -> bool:
            nonlocal stable
            quiet = await self._unpublished() == 0 and all(
                [
                    await self.bus.pending(g) == 0
                    for g in ("orders", "inventory", "payments", "notifications")
                ]
            )
            stable = stable + 1 if quiet else 0
            return stable >= 3

        await eventually(idle, timeout=8, interval=0.03, message="system did not become idle")


@pytest.fixture
async def cluster(tmp_path: Path) -> AsyncIterator[Cluster]:
    bus = InMemoryBus(max_deliveries=3, retry_delay_ms=30)
    common: dict[str, Any] = {
        "environment": "test",
        "jwt_secret": SECRET,
        "outbox_poll_ms": 10,
        "bus_max_deliveries": 3,
    }

    def db(name: str) -> str:
        return f"sqlite+aiosqlite:///{tmp_path / (name + '.db')}"

    provider = SimulatedProvider(Decimal("1000"))
    apps: dict[str, FastAPI] = {
        "orders": create_orders(OrdersSettings(**common, database_url=db("orders")), bus=bus),
        "inventory": create_inventory(
            InventorySettings(**common, database_url=db("inventory")), bus=bus
        ),
        "payments": create_payments(
            PaymentsSettings(**common, database_url=db("payments")), bus=bus, provider=provider
        ),
        "notifications": create_notifications(
            NotificationsSettings(**common, database_url=db("notifications")), bus=bus
        ),
    }
    async with AsyncExitStack() as stack:
        for app in apps.values():
            await stack.enter_async_context(app.router.lifespan_context(app))
        gw_settings = GatewaySettings(
            environment="test",
            jwt_secret=SECRET,
            orders_url="http://orders",
            inventory_url="http://inventory",
            payments_url="http://payments",
            notifications_url="http://notifications",
        )
        gateway_app = create_gateway(
            gw_settings,
            transport=AppRouter(apps),
            limiter=NoLimiter(),
            redis=FakeRedis(),  # type: ignore[arg-type]
        )
        await stack.enter_async_context(gateway_app.router.lifespan_context(gateway_app))
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=gateway_app), base_url="http://gateway"
        )
        stack.push_async_callback(client.aclose)
        yield Cluster(bus, client, provider, apps)


Check = Callable[[], Awaitable[bool]]
