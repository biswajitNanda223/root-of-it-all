"""Guided tour: boots a cluster (or attaches to one) and walks through the interesting distributed-systems cases.

uv run poe demo                     # boots everything itself, includes the kill -9 chaos scenario
uv run poe demo:attach              # against `poe up` (skips scenarios that need to kill processes)
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable

from tools.client import ShopClient, wait_for
from tools.cluster import Cluster

TTY = sys.stdout.isatty()
B, DIM, G, R, Y, C, X = (f"\033[{c}m" if TTY else "" for c in (1, 2, 32, 31, 33, 36, 0))
ARROW = {
    "order.placed": "orders",
    "inventory.reserved": "inventory",
    "inventory.rejected": "inventory",
    "inventory.released": "inventory",
    "payment.succeeded": "payments",
    "payment.failed": "payments",
    "order.confirmed": "orders",
    "order.cancelled": "orders",
}


def title(n: int, text: str, idea: str) -> None:
    print(f"\n{B}{C}[{n}] {text}{X}\n    {DIM}{idea}{X}")


def show_timeline(c: ShopClient, order_id: str, until: str | None = None) -> None:
    def done() -> bool:
        tl = _safe(c, order_id)
        return bool(tl) and (
            until in tl
            if until
            else tl[-1] in {"order.confirmed", "inventory.released", "order.cancelled"}
        )

    wait_for(done, timeout=30, what="timeline")
    tl = _safe(c, order_id)
    print("    " + f" {DIM}->{X} ".join(f"{ARROW.get(t, '?')}:{t.split('.')[1]}" for t in tl))


def _safe(c: ShopClient, order_id: str) -> list[str]:
    r = c.http.get(f"/api/timeline/{order_id}")
    return [e["type"] for e in r.json()["events"]] if r.status_code == 200 else []


def result(ok: bool, text: str) -> None:
    print(f"    {G if ok else R}{'OK ' if ok else 'FAIL'}{X} {text}")
    if not ok:
        raise SystemExit(1)


def scenarios(base_url: str, cluster: Cluster | None) -> None:
    alice = ShopClient(base_url, "alice")
    print(
        f"{B}Stock at the start:{X} "
        + ", ".join(f"{s}={alice.stock(s)}" for s in ("MUG-001", "PEN-001", "BOOK-042", "LAPTOP-9"))
    )

    title(
        1,
        "Happy path",
        "gateway -> orders -> (events) -> inventory -> payments -> orders; client sees 202 immediately",
    )
    t0 = time.perf_counter()
    r = alice.place([("MUG-001", 2)])
    print(
        f"    POST /api/orders -> {r.status_code} {r.json()['status']} "
        f"in {(time.perf_counter() - t0) * 1000:.0f} ms (saga continues asynchronously)"
    )
    o = alice.wait_status(r.json()["id"])
    show_timeline(alice, o["id"], "order.confirmed")
    result(
        o["status"] == "confirmed",
        f"confirmed, total {o['total']} (priced by inventory), MUG-001 stock now {alice.stock('MUG-001')}",
    )

    title(
        2,
        "Out of stock",
        "inventory rejects atomically; nothing is reserved, orders cancels itself",
    )
    o = alice.wait_status(alice.place([("MUG-001", 1), ("LAPTOP-9", 5)]).json()["id"])
    show_timeline(alice, o["id"])
    result(
        o["reason"] == "out_of_stock:LAPTOP-9" and alice.stock("MUG-001") == 18,
        f"cancelled ({o['reason']}); the mug in the same order was NOT taken",
    )

    title(
        3,
        "Declined card -> compensation",
        "saga step failed AFTER stock was reserved, so the reservation is released",
    )
    o = alice.wait_status(alice.place([("BOOK-042", 2)], "card_declined").json()["id"])
    show_timeline(alice, o["id"], "inventory.released")
    result(
        alice.stock("BOOK-042") == 5,
        f"cancelled ({o['reason']}); BOOK-042 back to {alice.stock('BOOK-042')}",
    )

    title(
        4,
        "Flaky payment provider -> retries",
        "payments fails twice; the bus redelivers; the third attempt succeeds",
    )
    t0 = time.perf_counter()
    o = alice.wait_status(alice.place([("PEN-001", 1)], "card_flaky").json()["id"])
    show_timeline(alice, o["id"], "order.confirmed")
    result(
        o["status"] == "confirmed",
        f"confirmed after retries in {time.perf_counter() - t0:.1f}s - the client never noticed",
    )

    title(
        5,
        "Provider down for good -> dead letter -> compensation",
        "after max deliveries the event is parked and the saga is told to unwind",
    )
    t0 = time.perf_counter()
    o = alice.wait_status(alice.place([("PEN-001", 1)], "card_broken").json()["id"], timeout=40)
    show_timeline(alice, o["id"], "inventory.released")
    result(
        o["reason"] == "psp_unavailable",
        f"cancelled ({o['reason']}) after {time.perf_counter() - t0:.1f}s instead of hanging forever",
    )

    title(6, "Idempotency key", "a client retry after a timeout must not create a second order")
    a = alice.place([("PEN-001", 1)], **{"Idempotency-Key": "demo-key-1"})
    b = alice.place([("PEN-001", 1)], **{"Idempotency-Key": "demo-key-1"})
    result(
        a.json()["id"] == b.json()["id"] and b.status_code == 200,
        f"same order {a.json()['id'][:8]} (replay answered with {b.status_code}, "
        f"Idempotent-Replayed={b.headers.get('idempotent-replayed')})",
    )
    alice.wait_status(a.json()["id"])

    title(
        7,
        "Concurrency: 8 customers, 5 books",
        "conditional UPDATEs mean you can never oversell, even under a race",
    )
    before = alice.stock("BOOK-042")
    ids = [alice.place([("BOOK-042", 1)]).json()["id"] for _ in range(8)]
    outcomes = [alice.wait_status(i)["status"] for i in ids]
    result(
        outcomes.count("confirmed") == before and alice.stock("BOOK-042") == 0,
        f"{outcomes.count('confirmed')} confirmed, {outcomes.count('cancelled')} cancelled, "
        f"stock {alice.stock('BOOK-042')} (never negative)",
    )

    if cluster is not None:
        title(
            8,
            "Chaos: kill -9 the payments service mid-saga",
            "no shutdown hooks, nothing acked - the order must wait, then finish exactly once after restart",
        )
        alice.http.post(
            "/api/inventory/MUG-001/restock",
            json={"qty": 10},
            headers={"Authorization": ShopClient(base_url, "admin").http.headers["Authorization"]},
        )
        cluster.kill("payments")
        print(f"    {Y}payments is DEAD{X}")
        oid = alice.place([("MUG-001", 1)]).json()["id"]
        alice.wait_status(oid, "reserved")
        time.sleep(1)
        print(
            f"    order is {alice.status(oid)} - accepted, stock reserved, waiting for payments (not failed, not lost)"
        )
        cluster.start("payments")
        print(f"    {G}payments restarted{X}; it resumes from its consumer group's last ack")
        o = alice.wait_status(oid, timeout=30)
        pay = alice.payment(oid).json()
        result(
            o["status"] == "confirmed" and pay["status"] == "succeeded",
            f"confirmed, charged exactly once (payment {pay['id'][:8]})",
        )

    print(f"\n{B}{G}All scenarios behaved correctly.{X}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--attach",
        nargs="?",
        const="http://127.0.0.1:8080",
        help="use a running cluster at this gateway URL",
    )
    args = ap.parse_args()
    run: Callable[[], None]
    if args.attach:

        def run() -> None:
            scenarios(args.attach, None)
    else:

        def run() -> None:
            with Cluster(quiet=True) as c:
                print(
                    f"{DIM}cluster up: gateway {c.base_url} (+ redis, orders, inventory, payments, notifications){X}"
                )
                scenarios(c.base_url, c)

    run()


if __name__ == "__main__":
    main()
