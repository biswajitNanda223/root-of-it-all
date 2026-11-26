"""Write each service's OpenAPI schema to docs/openapi/<service>.json (the published API contracts)."""

from __future__ import annotations

import json
from pathlib import Path

from shop_common.bus import InMemoryBus
from shop_gateway.main import create_app as gateway
from shop_inventory.main import create_app as inventory
from shop_notifications.main import create_app as notifications
from shop_orders.main import create_app as orders
from shop_payments.main import create_app as payments

OUT = Path(__file__).resolve().parent.parent / "docs" / "openapi"


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    bus = InMemoryBus()  # schemas are built without starting the apps, so no broker is needed
    apps = {
        "gateway": gateway(),
        "orders": orders(bus=bus),
        "inventory": inventory(bus=bus),
        "payments": payments(bus=bus),
        "notifications": notifications(bus=bus),
    }
    for name, app in apps.items():
        (OUT / f"{name}.json").write_text(json.dumps(app.openapi(), indent=2) + "\n")
        print(f"wrote docs/openapi/{name}.json")


if __name__ == "__main__":
    main()
