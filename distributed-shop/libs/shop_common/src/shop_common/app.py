"""One factory builds every service the same way."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, FastAPI
from sqlalchemy import MetaData

from shop_common.bus import EventBus, RedisStreamBus
from shop_common.db import Database
from shop_common.messaging import MessagingBase
from shop_common.runtime import ServiceRuntime
from shop_common.settings import ServiceSettings
from shop_common.web import (
    RequestContextMiddleware,
    configure_logging,
    health_router,
    register_error_handlers,
)

log = logging.getLogger(__name__)
Register = Callable[[ServiceRuntime], None]
Hook = Callable[[ServiceRuntime], Awaitable[None]]


def make_bus(settings: ServiceSettings) -> EventBus:
    return RedisStreamBus.from_url(
        settings.redis_url,
        stream=settings.stream_key,
        max_deliveries=settings.bus_max_deliveries,
        retry_delay_ms=settings.bus_retry_delay_ms,
        block_ms=settings.bus_block_ms,
    )


def create_service_app(
    settings: ServiceSettings,
    *,
    title: str,
    description: str,
    routers: Sequence[APIRouter],
    metadata: Sequence[MetaData] = (),
    register: Register | None = None,
    on_start: Hook | None = None,
    bus: EventBus | None = None,
    tags: list[dict[str, Any]] | None = None,
) -> FastAPI:
    """`bus` is the dependency-injection seam: tests pass an `InMemoryBus`, production gets Redis Streams."""
    settings.check_production()
    configure_logging(settings.service_name, settings.log_level, json_output=settings.log_json)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        db = Database(settings.database_url)
        await db.create_all(MessagingBase.metadata, *metadata)
        runtime = ServiceRuntime(settings, db, bus or make_bus(settings))
        app.state.runtime = runtime
        if register:
            register(runtime)
        if on_start:
            await on_start(runtime)
        await runtime.start()
        log.info("%s started (consumer %s)", settings.service_name, runtime.consumer_id)
        try:
            yield
        finally:
            await runtime.stop()
            log.info("%s stopped", settings.service_name)

    app = FastAPI(
        title=title,
        description=description,
        version="0.1.0",
        lifespan=lifespan,
        openapi_tags=(tags or []) + [{"name": "health", "description": "Liveness / readiness"}],
    )
    app.state.settings = settings
    app.add_middleware(RequestContextMiddleware, service=settings.service_name)
    register_error_handlers(app)
    app.include_router(health_router())
    for r in routers:
        app.include_router(r)
    return app


def runtime_of(request: Any) -> ServiceRuntime:
    rt: ServiceRuntime = request.app.state.runtime
    return rt
