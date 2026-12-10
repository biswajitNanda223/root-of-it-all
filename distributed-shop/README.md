# distributed-shop

An **event-driven distributed system** you can run, break and learn from — built with **uv** (workspace), **Poe the Poet**
(task runner) and **FastAPI**. Six processes, one real message broker, no framework magic:

```mermaid
flowchart LR
    client([client]) -->|HTTP + JWT| gw[gateway :8080<br/>auth · rate limit · circuit breaker]
    gw --> orders[orders :8001]
    gw --> inventory[inventory :8002]
    gw --> payments[payments :8003]
    gw --> notif[notifications :8004]
    orders & inventory & payments & notif <-->|events · consumer groups · DLQ| redis[(Redis Streams<br/>durable event log)]
    orders --- odb[(orders.db)]
    inventory --- idb[(inventory.db)]
    payments --- pdb[(payments.db)]
    notif --- ndb[(notifications.db)]
```

Placing an order is a **choreographed saga** — nobody orchestrates; each service reacts to the facts it hears:

```mermaid
sequenceDiagram
    autonumber
    participant C as client
    participant O as orders
    participant I as inventory
    participant P as payments
    C->>O: POST /api/orders (via gateway)
    O-->>C: 202 pending  (order + outbox row, one transaction)
    O-)I: order.placed
    I-)P: inventory.reserved (priced, stock taken)
    P-)O: payment.succeeded
    O-->>O: confirmed  → order.confirmed
    Note over I,P: payment fails? → payment.failed → order.cancelled → inventory.released (compensation)
```

## Quick start

```bash
uv sync                        # install the workspace (needs redis-server on PATH for the real broker)
uv run poe                     # list every task
uv run poe demo                # boots everything and walks through 8 scenarios, incl. kill -9 chaos  ⟵ start here
uv run poe up                  # boot the system and keep it running; docs at http://localhost:8080/docs
```

Log in at the gateway with `alice` / `alice-pw` (customer) or `admin` / `admin-pw`, then try
`POST /api/orders` with `{"lines":[{"sku":"MUG-001","qty":2}], "payment_method":"card_ok"}` and watch
`GET /api/timeline/{order_id}` or the live stream `GET /api/stream`. Payment methods simulate failures:
`card_declined`, `card_flaky` (outage ×2, then success), `card_broken` (never works).

## Poe tasks

| Task | What it does |
|---|---|
| `poe up` / `up:fresh` | Redis + all services as real processes (`--fresh` wipes data) |
| `poe demo` / `demo:attach` | guided scenarios (boots its own cluster, or attaches to `poe up`) |
| `poe svc <service> -p <port>` | one service with auto-reload (`poe redis` provides a broker) |
| `poe check` | CI gate: `lint` → `types` (mypy strict) → `test` |
| `poe test` · `test:fast` · `test:redis` | all tests · no Redis needed · only real-Redis tests |
| `poe e2e` | **chaos suite**: real processes + real Redis (kill -9, broker outage, breaker, replicas) |
| `poe cov` · `fmt` · `lint` · `types` | coverage · autofix · ruff · mypy |
| `poe openapi` | write `docs/openapi/<service>.json` |
| `poe compose:up` / `down` / `logs` | the same system in Docker Compose |

## Layout

```
distributed-shop/
├── libs/shop_common/     shared kernel: events, bus (Redis Streams + in-memory), outbox/inbox,
│                         resilience (breaker/retry), service runtime + app factory, JWT, test helpers
├── services/             gateway · orders · inventory · payments · notifications   (each: own DB, own tests)
├── tools/                cluster supervisor, guided demo, client, OpenAPI export (used by poe + e2e)
├── tests/integration/    whole cluster in ONE event loop (in-memory bus): every saga + failure path
├── tests/e2e/            real processes + real Redis: chaos experiments
├── docs/                 ARCHITECTURE · EVENTS · OPERATIONS · openapi/
├── Dockerfile · compose.yaml · pyproject.toml (uv workspace + all Poe tasks)
```

## What it demonstrates (and where to read the code)

| Concern | Technique | Code |
|---|---|---|
| No lost events | **Transactional outbox**: state change + event commit together; a relay publishes | `shop_common/messaging.py` |
| No double effects | **Inbox** (event id) + **business keys** (reservation per order, payment per order) + `Idempotency-Key` | `messaging.claim`, `inventory/service.py`, `orders/api.py` |
| Distributed transaction | **Choreographed saga** with **compensation** (`inventory.released`) | `orders/handlers.py`, `inventory/service.py` |
| Delivery | At-least-once, **consumer groups**, retry by redelivery, **dead-letter queue + hook** | `shop_common/bus.py` |
| Crash recovery | Pending entries are reclaimed (`XAUTOCLAIM`) by any replica | `bus.RedisStreamBus.consume` |
| Scale-out | Replicas share a group; stock decrements are conditional `UPDATE`s | e2e `second_payments_replica…` |
| Cascading failure | **Circuit breaker** + timeouts + retry only for idempotent calls | `shop_common/resilience.py`, `gateway/proxy.py` |
| Overload | Per-user **rate limit** in Redis, **fail-open** if Redis is down | `gateway/ratelimit.py` |
| Observability | One **correlation id** per saga (= HTTP request id) + **causation chain** | `shop_common/events.py`, `/api/timeline/{id}` |
| CQRS | `notifications` is a read model built only from events (+ SSE) | `services/notifications` |
| Testing | one **bus contract suite** run against memory *and* Redis; in-process cluster; chaos e2e | `libs/.../test_bus_contract.py` |

Read [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the reasoning and the failure matrix,
[docs/EVENTS.md](docs/EVENTS.md) for the event contract and [docs/OPERATIONS.md](docs/OPERATIONS.md) for the runbook.

## Honest limits (it is an example, not a product)
SQLite per service and `create_all` instead of Alembic migrations (the sibling monorepo shows the Alembic setup); a single
Redis node; the SSE broadcaster is in-process; HS256 with a shared secret instead of an identity provider; the payment
provider is simulated. [ARCHITECTURE.md § Limitations](docs/ARCHITECTURE.md#limitations-and-what-production-would-change)
lists what each would change.
