from __future__ import annotations

from fastapi import FastAPI

from shop_common.app import create_service_app
from shop_common.bus import EventBus
from shop_common.runtime import ServiceRuntime
from shop_notifications import api, handlers
from shop_notifications.broadcast import Broadcaster
from shop_notifications.models import Base
from shop_notifications.settings import NotificationsSettings, get_settings

DESCRIPTION = """
**Notifications service** - a *read model* (CQRS) built purely from the event stream.

It listens to every event, stores a per-order **timeline** (with correlation / causation ids, so you can see the whole
causal chain across services) and pushes new entries to clients over **Server-Sent Events**.
"""


def create_app(
    settings: NotificationsSettings | None = None, *, bus: EventBus | None = None
) -> FastAPI:
    broadcaster = Broadcaster()

    def register(rt: ServiceRuntime) -> None:
        handlers.register(rt, broadcaster)

    app = create_service_app(
        settings or get_settings(),
        title="Notifications service",
        description=DESCRIPTION,
        routers=[api.router],
        metadata=[Base.metadata],
        register=register,
        bus=bus,
        tags=[{"name": "notifications", "description": "Order timelines and live stream."}],
    )
    app.state.broadcaster = broadcaster
    return app


def app_factory() -> FastAPI:
    return create_app()
