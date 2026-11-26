"""Run the whole system as real OS processes: Redis + gateway + orders + inventory + payments + notifications.

    uv run python -m tools.cluster up            # foreground, Ctrl-C stops everything     (poe up)
    uv run python -m tools.cluster up --port-base 9000 --fresh

`Cluster` is also imported by tools/demo.py and by tests/e2e, which use `kill()` / `start()` for chaos experiments.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
COLORS = {
    "redis": 31,
    "gateway": 36,
    "orders": 32,
    "inventory": 33,
    "payments": 35,
    "notifications": 34,
}


@dataclass(frozen=True)
class ServiceSpec:
    name: str


SERVICES = [
    ServiceSpec("orders"),
    ServiceSpec("inventory"),
    ServiceSpec("payments"),
    ServiceSpec("notifications"),
    ServiceSpec("gateway"),  # started last: it needs the others to answer its readiness probe
]


def _color(name: str, text: str) -> str:
    return f"\033[{COLORS.get(name, 37)}m{text}\033[0m" if sys.stdout.isatty() else text


class Cluster:
    def __init__(
        self,
        *,
        port_base: int = 8080,
        redis_port: int | None = None,
        data_dir: Path | None = None,
        quiet: bool = False,
        env: dict[str, str] | None = None,
    ) -> None:
        self.gateway_port = port_base
        # defaults: gateway 8080, orders 8001, inventory 8002, payments 8003, notifications 8004; shifted together
        shift = port_base - 8080
        self.ports = {
            "gateway": 8080 + shift,
            "orders": 8001 + shift,
            "inventory": 8002 + shift,
            "payments": 8003 + shift,
            "notifications": 8004 + shift,
        }
        self.redis_port = redis_port or 6390 + shift % 1000
        self.data_dir = data_dir or Path(tempfile.mkdtemp(prefix="shop-"))
        self.quiet = quiet
        self.extra_env = env or {}
        self.procs: dict[str, subprocess.Popen[str]] = {}
        self._pumps: list[threading.Thread] = []

    # --------------------------------------------------------------------------------- urls
    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.gateway_port}"

    def url(self, service: str) -> str:
        return f"http://127.0.0.1:{self.ports[service]}"

    @property
    def redis_url(self) -> str:
        return f"redis://127.0.0.1:{self.redis_port}/0"

    # ------------------------------------------------------------------------------- process
    def _env(self) -> dict[str, str]:
        d = self.data_dir
        env = {
            **os.environ,
            "SHOP_REDIS_URL": self.redis_url,
            "SHOP_JWT_SECRET": "cluster-secret-0123456789abcdef0123456789",
            "SHOP_LOG_LEVEL": "INFO",
            "SHOP_BUS_RETRY_DELAY_MS": "300",
            "SHOP_BUS_MAX_DELIVERIES": "4",
            "SHOP_BUS_BLOCK_MS": "200",
            "SHOP_OUTBOX_POLL_MS": "50",
            "ORDERS_DATABASE_URL": f"sqlite+aiosqlite:///{d}/orders.db",
            "INVENTORY_DATABASE_URL": f"sqlite+aiosqlite:///{d}/inventory.db",
            "PAYMENTS_DATABASE_URL": f"sqlite+aiosqlite:///{d}/payments.db",
            "NOTIFICATIONS_DATABASE_URL": f"sqlite+aiosqlite:///{d}/notifications.db",
            "SHOP_ORDERS_URL": self.url("orders"),
            "SHOP_INVENTORY_URL": self.url("inventory"),
            "SHOP_PAYMENTS_URL": self.url("payments"),
            "SHOP_NOTIFICATIONS_URL": self.url("notifications"),
            "PYTHONUNBUFFERED": "1",
            **self.extra_env,
        }
        return env

    def _spawn(self, name: str, argv: list[str], env: dict[str, str]) -> None:
        proc = subprocess.Popen(
            argv,
            cwd=ROOT,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        self.procs[name] = proc
        t = threading.Thread(target=self._pump, args=(name, proc), daemon=True)
        t.start()
        self._pumps.append(t)

    def _pump(self, name: str, proc: subprocess.Popen[str]) -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            if not self.quiet:
                print(f"{_color(name, f'{name:>13} |')} {line.rstrip()}", flush=True)

    def start_redis(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        rdir = self.data_dir / "redis"
        rdir.mkdir(exist_ok=True)
        # AOF on: events survive a broker restart (Redis is the durable log of the system)
        self._spawn(
            "redis",
            [
                "redis-server",
                "--port",
                str(self.redis_port),
                "--bind",
                "127.0.0.1",
                "--dir",
                str(rdir),
                "--appendonly",
                "yes",
                "--appendfsync",
                "everysec",
                "--save",
                "",
            ],
            os.environ.copy(),
        )
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                import socket

                with socket.create_connection(("127.0.0.1", self.redis_port), timeout=0.2):
                    return
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("redis did not start")

    def start(self, service: str) -> None:
        if service == "redis":
            return self.start_redis()
        port = self.ports[service]
        self._spawn(
            service,
            [
                sys.executable,
                "-m",
                "uvicorn",
                f"shop_{service}.main:app_factory",
                "--factory",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--log-level",
                "warning",
                "--no-server-header",
            ],
            self._env() | {"SHOP_SERVICE_NAME": service},
        )

    def start_replica(self, service: str, instance: str) -> None:
        """A second process of the same service (same consumer group, own port): horizontal scale-out."""
        self._spawn(
            instance,
            [
                sys.executable,
                "-m",
                "uvicorn",
                f"shop_{service}.main:app_factory",
                "--factory",
                "--host",
                "127.0.0.1",
                "--port",
                str(self.ports[instance]),
                "--log-level",
                "warning",
            ],
            self._env() | {"SHOP_SERVICE_NAME": service},
        )

    def kill(self, service: str, *, graceful: bool = False) -> None:
        """`graceful=False` is kill -9: no shutdown hooks, no acks - the harshest failure."""
        proc = self.procs.pop(service, None)
        if proc is None:
            return
        proc.send_signal(signal.SIGTERM if graceful else signal.SIGKILL)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=10)

    def is_running(self, service: str) -> bool:
        p = self.procs.get(service)
        return p is not None and p.poll() is None

    # ---------------------------------------------------------------------------- lifecycle
    def up(self, *, timeout: float = 40.0) -> Cluster:
        self.start_redis()
        for spec in SERVICES:
            self.start(spec.name)
        self.wait_ready(timeout)
        return self

    def wait_ready(self, timeout: float = 40.0) -> None:
        deadline = time.monotonic() + timeout
        last = ""
        while time.monotonic() < deadline:
            dead = [n for n, p in self.procs.items() if p.poll() is not None]
            if dead:
                raise RuntimeError(f"process(es) exited during startup: {dead}")
            try:
                r = httpx.get(f"{self.base_url}/health/ready", timeout=2)
                if r.status_code == 200:
                    return
                last = r.text
            except httpx.HTTPError as exc:
                last = repr(exc)
            time.sleep(0.2)
        raise RuntimeError(f"cluster not ready after {timeout}s: {last}")

    def down(self) -> None:
        for name in [*(n for n in self.procs if n not in {"redis", "gateway"}), "gateway", "redis"]:
            self.kill(name, graceful=True)

    def cleanup(self) -> None:
        shutil.rmtree(self.data_dir, ignore_errors=True)

    def __enter__(self) -> Cluster:
        return self.up()

    def __exit__(self, *exc: object) -> None:
        self.down()
        self.cleanup()


def main() -> None:
    ap = argparse.ArgumentParser(description="Run the distributed shop as real processes")
    ap.add_argument("command", choices=["up"])
    ap.add_argument("--port-base", type=int, default=8080)
    ap.add_argument("--data-dir", type=Path, default=ROOT / ".data" / "cluster")
    ap.add_argument("--fresh", action="store_true", help="wipe the data dir first")
    args = ap.parse_args()
    if args.fresh and args.data_dir.exists():
        shutil.rmtree(args.data_dir)
    cluster = Cluster(port_base=args.port_base, data_dir=args.data_dir)
    try:
        cluster.up()
        print(f"\n  gateway  {cluster.base_url}/docs   (alice/alice-pw, admin/admin-pw)")
        for name in ("orders", "inventory", "payments", "notifications"):
            print(f"  {name:<13}{cluster.url(name)}/docs")
        print("\n  Ctrl-C to stop\n", flush=True)
        while all(cluster.is_running(n) for n in cluster.procs):
            time.sleep(0.5)
        print("a process exited; shutting down")
    except KeyboardInterrupt:
        print("\nstopping...")
    finally:
        cluster.down()


if __name__ == "__main__":
    main()
