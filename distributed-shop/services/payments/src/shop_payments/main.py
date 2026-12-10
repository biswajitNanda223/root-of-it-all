from __future__ import annotations

from fastapi import FastAPI

from shop_common.app import create_service_app
from shop_common.bus import EventBus
from shop_common.runtime import ServiceRuntime
from shop_payments import api, handlers
from shop_payments.models import Base
from shop_payments.provider import PaymentProvider, SimulatedProvider
from shop_payments.settings import PaymentsSettings, get_settings

DESCRIPTION = """
**Payments service** - charges an order once stock is reserved.

* One payment per order (natural idempotency); duplicate deliveries are ignored.
* Provider outages are **retried by the bus**; when retries are exhausted the **dead-letter hook** emits
  `payment.failed`, so the saga compensates instead of hanging.
* The provider is a port: `SimulatedProvider` has deterministic failure modes (`card_ok`, `card_declined`,
  `card_flaky`, `card_broken`).
"""


def create_app(
    settings: PaymentsSettings | None = None,
    *,
    bus: EventBus | None = None,
    provider: PaymentProvider | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    chosen = provider or SimulatedProvider(settings.credit_limit)

    def register(rt: ServiceRuntime) -> None:
        handlers.register(rt, chosen)

    return create_service_app(
        settings,
        title="Payments service",
        description=DESCRIPTION,
        routers=[api.router],
        metadata=[Base.metadata],
        register=register,
        bus=bus,
        tags=[{"name": "payments", "description": "Look up charges."}],
    )


def app_factory() -> FastAPI:
    return create_app()
