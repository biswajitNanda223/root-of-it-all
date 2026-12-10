# Architecture

## 1. Goals and the shape that follows
* Independent services that can fail, restart and scale **separately**.
* No distributed transactions: each service commits locally; consistency is reached through events (**eventual consistency**).
* Anything that can be retried **will** be retried, so every handler is **idempotent**.

Services own their data (database per service) and talk only through the gateway (clients → services, HTTP) and the event
log (services ↔ services). No service calls another service synchronously.

| Service | Owns | Consumes | Emits | Notes |
|---|---|---|---|---|
| gateway | – | – | – | JWT, rate limit, circuit breaker, correlation id, aggregated health |
| orders | orders, outbox, inbox | `inventory.reserved/rejected`, `payment.succeeded/failed` | `order.placed/confirmed/cancelled` | state machine |
| inventory | stock, reservations | `order.placed`, `order.cancelled` | `inventory.reserved/rejected/released` | all-or-nothing, exact release |
| payments | payments | `inventory.reserved` | `payment.succeeded/failed` | provider port, DLQ hook |
| notifications | timeline (read model) | all events | – | SSE stream, CQRS read side |

## 2. Why choreography (and not an orchestrator)
Each step only needs to know *what happened*, not *who is next*. Adding "fraud check" means a new service that consumes
`inventory.reserved` and emits `fraud.cleared`; no existing service changes (payments would consume the new event instead).
The price: the end-to-end flow is not written in one place. We pay it back with the **timeline read model**
(`/api/timeline/{order_id}`), which shows the causal chain (`causation_id`) and one `correlation_id` for the whole saga.
When a flow grows many branches, an orchestrator (e.g. a saga coordinator service) is the better trade.

## 3. The reliability core (`shop_common`)

### 3.1 Transactional outbox — never lose an event
```
HTTP/handler ──▶ [ BEGIN; update business rows; INSERT outbox(event); COMMIT ]      (one local transaction)
OutboxRelay  ──▶ SELECT unpublished ORDER BY id → XADD to Redis → mark published    (polling loop)
```
Publishing straight to the broker would give two bad outcomes (state saved/event lost, or event sent/state rolled back).
With the outbox, a crash after commit still publishes later; a rollback publishes nothing. The relay can duplicate (crash after
`XADD`, before marking) — hence the inbox. Verified by `test_outbox_only_publishes_committed_events` and
`test_outbox_survives_broker_outage`, and live by the Redis-outage e2e (orders accepted while Redis is down).

### 3.2 Inbox + business keys — never apply twice
`runtime.once(event)` opens a transaction, inserts `(event_id, consumer)` into `inbox` (unique), then runs the handler's
changes in the **same transaction**. A duplicate delivery hits the constraint and is skipped; a failed handler rolls the
inbox row back so the retry runs. Two layers, because they catch different duplicates:

| Duplicate | Caught by |
|---|---|
| broker redelivers the same message | inbox (event id) |
| a different event for work already done | business key (one `reservation` per order, one `payment` per order) |
| client retries `POST /orders` | `Idempotency-Key` (`UNIQUE(customer_id, key)`) |

> **War story (in the test-suite).** SQLite + the default pysqlite driver does not `BEGIN` before a `SAVEPOINT`, so the
> inbox claim's savepoint became the outermost transaction and its `RELEASE` **committed** — a failed handler's rollback no
> longer removed the claim, the retry looked like a duplicate, and a payment event was silently dropped. Fixed by taking
> transaction control from the driver (`BEGIN IMMEDIATE`, WAL) in `shop_common/db.py`; regression test:
> `test_rollback_also_undoes_the_inbox_claim`.

### 3.3 The bus — delivery semantics
Behind one `EventBus` protocol, two implementations verified by **one contract suite** (`test_bus_contract.py`, run against
both): in-memory for tests, **Redis Streams** for real.

* Every consumer **group** gets every event; replicas in a group share the work (`XREADGROUP`).
* A handler that raises is retried after `retry_delay` up to `max_deliveries`, then **dead-lettered** (`shop:events:dlq`)
  and acknowledged; the service's `on_dead_letter` hook may compensate (payments emits `payment.failed`).
* A consumer that dies mid-message leaves it **pending**; any replica reclaims it after `retry_delay` (`XAUTOCLAIM`).
  Reads use `count=1` on purpose: a prefetched batch would sit idle and a sibling's reclaim would steal (double-process) it.
* Poison messages (undecodable) are dead-lettered immediately. Broker outages are survived: the consume loop backs off and resumes.
* Delivery is **at-least-once and unordered across replicas** — correctness comes from idempotency and the state machine, not from ordering.

### 3.4 Resilience for synchronous calls (gateway)
* **Circuit breaker** per upstream: closed → open after N consecutive failures → half-open probe after a timeout → closed.
  While open, calls fail in microseconds instead of piling up on a dead service (`test_circuit_breaker_opens_fast_then_recovers`).
* **Timeouts** everywhere; **retries only for idempotent methods** (a replayed `POST` could create two orders).
* **Rate limit** per user, fixed window in Redis; **fail-open** if Redis is unavailable — a limiter must not become a single
  point of failure for the API.

## 4. Sequence diagrams

### Happy path
```mermaid
sequenceDiagram
    participant C as client
    participant G as gateway
    participant O as orders
    participant R as Redis stream
    participant I as inventory
    participant P as payments
    participant N as notifications
    C->>G: POST /api/orders (JWT)
    G->>O: forward (+X-Request-ID)
    O->>O: TX{ order=pending, outbox(order.placed) }
    O-->>C: 202 Accepted
    O->>R: relay: order.placed
    R->>I: deliver (group inventory)
    I->>I: TX{ inbox, stock-=, reservation, outbox(inventory.reserved) }
    I->>R: inventory.reserved
    R->>P: deliver
    P->>P: TX{ inbox, charge, payment, outbox(payment.succeeded) }
    P->>R: payment.succeeded
    R->>O: deliver  (order → confirmed, outbox(order.confirmed))
    R-->>N: every event → timeline + SSE
```

### Payment fails → compensation
```mermaid
sequenceDiagram
    participant O as orders
    participant I as inventory
    participant P as payments
    P-)O: payment.failed (declined, or retries exhausted → dead-letter hook)
    O-)O: order → cancelled
    O-)I: order.cancelled
    I-)I: release exactly what was reserved (once)
    I-)O: inventory.released (recorded in timeline)
```

## 5. Failure matrix (each row is an automated test)

| What breaks | What the user/system sees | Why it is safe | Test |
|---|---|---|---|
| `kill -9` payments mid-saga | order waits in `reserved`; confirms after restart | message stays pending in its group; inbox/payment key prevent double charge | `e2e::kill_dash_9_payments…` |
| inventory down | API still accepts orders (`pending`); they complete after restart | the stream is the buffer; group resumes from last ack | `e2e::inventory_outage…` |
| Redis down | `/health/ready` 503, orders still accepted (limiter fails open), complete after Redis returns | events wait in the outbox; AOF keeps the stream | `e2e::redis_outage…` |
| orders down | gateway answers 503 immediately once the breaker opens, recovers by itself | breaker + half-open probe | `e2e::circuit_breaker…` |
| payment provider flaky | client unaware; order confirms after retries | bus redelivery | `saga::flaky_provider…` |
| payment provider dead | order cancelled with `psp_unavailable`, stock released | dead-letter hook compensates | `saga::dead_lettered_payment…` |
| card declined / over limit | order cancelled, stock released | business failure → compensation | `saga::declined…`, `credit_limit…` |
| out of stock / partial availability | cancelled; nothing reserved | savepoint undoes partial decrements | `saga::out_of_stock`, `partial_availability…` |
| 9 buyers, 5 items | exactly 5 confirmed | conditional `UPDATE … WHERE stock >= qty` | `saga::concurrent_orders…` |
| duplicate delivery | no second effect | inbox + business key | `saga::duplicate_deliveries…` |
| client retries POST | same order returned (200) | idempotency key | `saga::idempotency_key…` |
| second consumer replica | work shared, one payment per order | consumer group | `e2e::second_payments_replica…` |
| slow SSE client | dropped, others unaffected | bounded queues | `notifications::broadcaster…` |

## 6. Consistency model
Writes are strongly consistent *inside* a service; across services the system is **eventually consistent**. Observable
consequence (visible in the e2e tests): the order may be `confirmed` a few milliseconds before the notifications timeline
shows `order.confirmed`. Clients should poll the order (source of truth) or listen on the SSE stream, not assume instant
read-model updates.

## Limitations and what production would change
| Here | Production |
|---|---|
| SQLite + `create_all` | Postgres + Alembic per service (see the sibling monorepo for the Alembic layout); outbox relay with `FOR UPDATE SKIP LOCKED` |
| one Redis node | Redis with replication/Sentinel, or Kafka/NATS JetStream/RabbitMQ behind the same `EventBus` protocol |
| fixed retry delay | exponential backoff with jitter per message (e.g. delayed re-publish) |
| HS256 shared secret, demo users | OIDC identity provider, asymmetric keys, per-service audiences |
| in-process SSE broadcaster | Redis pub/sub or per-replica groups so any replica serves any client |
| simulated payment provider (attempt counter in memory) | real PSP adapter with idempotency keys on the provider side |
| logs only | OpenTelemetry traces propagated via `correlation_id`, metrics (consumer lag, DLQ depth, breaker state), alerts |
| stream trimmed by length | retention policy + archiving; schema registry for event contracts |
