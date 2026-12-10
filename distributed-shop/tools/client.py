"""A tiny synchronous client for the gateway, shared by the demo script and the e2e tests."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import httpx

TERMINAL = {"confirmed", "cancelled"}


def wait_for(
    check: Callable[[], bool],
    *,
    timeout: float = 20.0,
    interval: float = 0.1,
    what: str = "condition",
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(interval)
    raise TimeoutError(f"timed out after {timeout}s waiting for {what}")


class ShopClient:
    def __init__(self, base_url: str, user: str = "alice", password: str | None = None) -> None:
        self.http = httpx.Client(base_url=base_url, timeout=10)
        pw = password or ("admin-pw" if user == "admin" else "alice-pw")
        r = self.http.post("/auth/token", data={"username": user, "password": pw})
        r.raise_for_status()
        self.http.headers["Authorization"] = f"Bearer {r.json()['access_token']}"

    def place(
        self, lines: list[tuple[str, int]], method: str = "card_ok", **headers: str
    ) -> httpx.Response:
        body = {"lines": [{"sku": s, "qty": q} for s, q in lines], "payment_method": method}
        return self.http.post("/api/orders", json=body, headers=headers)

    def order(self, order_id: str) -> dict[str, Any]:
        r = self.http.get(f"/api/orders/{order_id}")
        r.raise_for_status()
        return r.json()  # type: ignore[no-any-return]

    def status(self, order_id: str) -> str:
        return str(self.order(order_id)["status"])

    def wait_status(self, order_id: str, *statuses: str, timeout: float = 20.0) -> dict[str, Any]:
        wanted = set(statuses) or TERMINAL
        wait_for(
            lambda: self.status(order_id) in wanted,
            timeout=timeout,
            what=f"order {order_id[:8]} -> {sorted(wanted)}",
        )
        return self.order(order_id)

    def stock(self, sku: str) -> int:
        return int(self.http.get(f"/api/inventory/{sku}").json()["stock"])

    def timeline(self, order_id: str) -> list[str]:
        r = self.http.get(f"/api/timeline/{order_id}")
        r.raise_for_status()
        return [e["type"] for e in r.json()["events"]]

    def payment(self, order_id: str) -> httpx.Response:
        return self.http.get(f"/api/payments/{order_id}")

    def close(self) -> None:
        self.http.close()
