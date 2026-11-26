"""The system as it really runs: six OS processes talking over real HTTP and a real Redis.

Chaos experiments follow one pattern: break something -> show the system degrades gracefully -> repair it ->
show it converges to the correct state with exactly-once effects.
"""

from __future__ import annotations

import json
import threading
import time

import httpx
import pytest

from tools.client import ShopClient, wait_for
from tools.cluster import Cluster

pytestmark = pytest.mark.e2e


def test_happy_path_through_the_gateway(cluster: Cluster, alice: ShopClient) -> None:
    r = alice.place([("MUG-001", 2)])
    assert r.status_code == 202
    order = alice.wait_status(r.json()["id"])
    assert order["status"] == "confirmed"
    # the timeline is a read model fed by events: eventually consistent, so wait for it instead of assuming
    wait_for(
        lambda: (
            alice.timeline(order["id"])
            == ["order.placed", "inventory.reserved", "payment.succeeded", "order.confirmed"]
        ),
        what="timeline to catch up",
    )
    assert alice.stock("MUG-001") == 18
    assert httpx.get(f"{cluster.base_url}/health/ready").json()["checks"] == {
        "redis": True,
        "orders": True,
        "inventory": True,
        "payments": True,
        "notifications": True,
    }


def test_compensation_across_real_services(cluster: Cluster, alice: ShopClient) -> None:
    order = alice.wait_status(alice.place([("MUG-001", 3)], "card_declined").json()["id"])
    assert order["reason"] == "card_declined"
    wait_for(lambda: alice.stock("MUG-001") == 20, what="stock released")
    wait_for(
        lambda: alice.timeline(order["id"])[-1] == "inventory.released", what="release recorded"
    )


def test_dead_letter_compensation_with_a_permanently_broken_provider(
    cluster: Cluster, alice: ShopClient
) -> None:
    order = alice.wait_status(alice.place([("PEN-001", 2)], "card_broken").json()["id"], timeout=30)
    assert order["reason"] == "psp_unavailable"
    wait_for(lambda: alice.stock("PEN-001") == 100, what="stock released")


def test_sse_stream_pushes_the_saga_live(cluster: Cluster, alice: ShopClient) -> None:
    seen: list[str] = []
    stop = threading.Event()

    def listen() -> None:
        with (
            httpx.Client(timeout=httpx.Timeout(10, read=None)) as c,
            c.stream(
                "GET", f"{cluster.base_url}/api/stream", headers=dict(alice.http.headers)
            ) as r,
        ):
            for line in r.iter_lines():
                if stop.is_set():
                    return
                if line.startswith("data:"):
                    seen.append(json.loads(line[5:])["type"])

    t = threading.Thread(target=listen, daemon=True)
    t.start()
    time.sleep(0.5)  # let the subscription establish
    order_id = alice.place([("PEN-001", 1)]).json()["id"]
    wait_for(lambda: "order.confirmed" in seen, timeout=15, what="live order.confirmed over SSE")
    stop.set()
    assert seen[:2] == ["order.placed", "inventory.reserved"]
    alice.wait_status(order_id)


# =============================================================================================== chaos
def test_kill_dash_9_payments_mid_saga_then_recover_exactly_once(
    cluster: Cluster, alice: ShopClient
) -> None:
    cluster.kill("payments")  # SIGKILL: no shutdown hook, nothing acked
    order_id = alice.place([("MUG-001", 2)]).json()["id"]
    alice.wait_status(
        order_id, "reserved"
    )  # inventory finished; the order WAITS instead of failing
    time.sleep(1.0)
    assert alice.status(order_id) == "reserved"
    assert alice.stock("MUG-001") == 18

    cluster.start(
        "payments"
    )  # the replacement replays the stream from its consumer group's last ack
    order = alice.wait_status(order_id, timeout=30)
    assert order["status"] == "confirmed"
    pay = alice.payment(order_id).json()
    assert pay["status"] == "succeeded"
    assert alice.stock("MUG-001") == 18  # nothing was reserved or charged twice


def test_inventory_outage_makes_orders_wait_not_fail(cluster: Cluster, alice: ShopClient) -> None:
    cluster.kill("inventory")
    ids = [
        alice.place([("PEN-001", 1)]).json()["id"] for _ in range(3)
    ]  # the API keeps accepting orders
    time.sleep(1.0)
    assert {alice.status(i) for i in ids} == {"pending"}
    cluster.start("inventory")
    for i in ids:
        assert alice.wait_status(i, timeout=30)["status"] == "confirmed"
    assert alice.stock("PEN-001") == 97


def test_redis_outage_and_restart_loses_nothing(cluster: Cluster, alice: ShopClient) -> None:
    ready_before = httpx.get(f"{cluster.base_url}/health/ready").status_code
    assert ready_before == 200
    cluster.kill("redis", graceful=True)  # AOF flushed on shutdown
    time.sleep(0.5)
    assert (
        httpx.get(f"{cluster.base_url}/health/ready").status_code == 503
    )  # honest health while degraded
    r = alice.place(
        [("MUG-001", 1)]
    )  # gateway limiter fails OPEN; orders commits order + outbox row locally
    assert r.status_code == 202
    order_id = r.json()["id"]
    time.sleep(1.0)
    assert alice.status(order_id) == "pending"  # the event waits in the transactional outbox

    cluster.start("redis")
    order = alice.wait_status(order_id, timeout=40)
    assert order["status"] == "confirmed"
    wait_for(
        lambda: httpx.get(f"{cluster.base_url}/health/ready").status_code == 200,
        what="cluster healthy again",
    )


def test_circuit_breaker_opens_fast_then_recovers(cluster: Cluster, alice: ShopClient) -> None:
    cluster.kill("orders")
    codes = [alice.http.get("/api/orders").status_code for _ in range(6)]
    assert set(codes) == {503}
    t0 = time.perf_counter()
    r = alice.http.get("/api/orders")
    assert r.status_code == 503
    assert "circuit open" in r.json()["detail"]
    assert time.perf_counter() - t0 < 0.5  # fail fast: no connection attempt, no timeout wait
    admin = ShopClient(cluster.base_url, "admin")
    states = {b["name"]: b["state"] for b in admin.http.get("/admin/breakers").json()}
    assert states["orders"] == "open"

    cluster.start("orders")
    wait_for(
        lambda: alice.http.get("/api/orders").status_code == 200,
        timeout=30,
        what="breaker half-open -> closed",
    )
    admin.close()


def test_a_second_payments_replica_shares_the_load_without_double_charging(
    cluster: Cluster, alice: ShopClient
) -> None:
    cluster.ports["payments-2"] = cluster.ports["payments"] + 100
    cluster.start_replica("payments", "payments-2")
    ids = [alice.place([("PEN-001", 1)]).json()["id"] for _ in range(8)]
    for i in ids:
        assert alice.wait_status(i, timeout=30)["status"] == "confirmed"
    payments = [alice.payment(i).json() for i in ids]
    assert (
        len({p["id"] for p in payments}) == 8
    )  # exactly one payment per order, however many replicas
    assert alice.stock("PEN-001") == 92
    assert cluster.is_running("payments")
    assert cluster.is_running("payments-2")
