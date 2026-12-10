# Operations runbook

## Run
| Goal | Command |
|---|---|
| Everything locally (real processes) | `uv run poe up` (gateway :8080; each service has `/docs`) |
| One service with reload | `uv run poe redis` + `uv run poe svc orders -p 8001` |
| Docker | `uv run poe compose:up` (only the gateway port is published) |

## Configuration (env vars, prefix `SHOP_` unless noted)
| Variable | Default | Meaning |
|---|---|---|
| `REDIS_URL` | `redis://localhost:6379/0` | broker |
| `JWT_SECRET` | dev value | **must** be set when `SHOP_ENVIRONMENT=production` (startup fails otherwise) |
| `ORDERS_DATABASE_URL` … `NOTIFICATIONS_DATABASE_URL` (no prefix) | `sqlite+aiosqlite:///./.data/<svc>.db` | one database per service |
| `BUS_MAX_DELIVERIES` | 5 | deliveries before dead-lettering |
| `BUS_RETRY_DELAY_MS` | 500 | idle time before a failed/abandoned message is retried or reclaimed |
| `OUTBOX_POLL_MS` | 100 | outbox relay polling interval |
| `ORDERS_URL`, `INVENTORY_URL`, `PAYMENTS_URL`, `NOTIFICATIONS_URL` | localhost ports | gateway upstreams |
| `BREAKER_FAILURE_THRESHOLD` / `BREAKER_RESET_SECONDS` | 5 / 10 | gateway circuit breaker |
| `RATE_LIMIT_PER_MINUTE` | 120 | per user |

## Health
* `GET /health/live` – process is up. `GET /health/ready` – database **and** broker reachable (503 otherwise).
* Gateway `GET /health/ready` aggregates redis + every upstream; `GET /admin/breakers` (admin token) shows breaker states.

## Inspecting the broker
```bash
redis-cli XLEN shop:events                          # events ever published (trimmed at ~100k)
redis-cli XINFO GROUPS shop:events                  # per service: consumers, pending, lag
redis-cli XPENDING shop:events payments             # delivered-but-unacked (a stuck/crashed consumer shows here)
redis-cli XRANGE shop:events:dlq - +                # dead letters: error, group, deliveries, original event
```

## Playbooks
| Symptom | Likely cause | Action |
|---|---|---|
| Orders stuck in `pending` | inventory down or lagging | `XINFO GROUPS` → `lag` on group `inventory`; restart it – it resumes from its last ack |
| Orders stuck in `reserved` | payments down | same for group `payments`; nothing is lost, nothing is charged twice |
| Entries in `shop:events:dlq` | handler failed `BUS_MAX_DELIVERIES` times | read `error`; fix the cause; the saga was already compensated by the dead-letter hook (payments) – re-inject manually only if the business wants the retry (`XADD shop:events * type … data …`, new event id) |
| Gateway 503 "circuit open" | an upstream failed `BREAKER_FAILURE_THRESHOLD` times in a row | fix/restart the upstream; the breaker half-opens after `BREAKER_RESET_SECONDS` and closes on the first success |
| `/health/ready` 503 on a service | broker or DB unreachable | restore Redis; events accepted meanwhile wait in the **outbox** and flush automatically |
| Duplicate side effect suspected | – | check `inbox` (event id) and the business key tables (`reservations`, `payments.order_id` unique) |

## Scaling
* **Consumers**: run more replicas of a service – same group, work is shared (`poe e2e` proves exactly-once effects with two payments replicas).
* **Gateway**: stateless; rate limiting is shared through Redis.
* **Per-service database**: SQLite is single-node. Move to Postgres to run several writers; then make the outbox relay use
  `SELECT … FOR UPDATE SKIP LOCKED` so replicas do not publish the same row twice (consumers would dedupe, but it wastes work).
* **Notifications SSE**: the broadcaster is in-process. With several replicas every event reaches *one* replica (same group);
  give each replica its own group, or fan out through Redis pub/sub, to serve any client from any replica.

## Backup / durability
Redis runs with AOF (`appendfsync everysec`) in the Compose/cluster setups; service data lives on per-service volumes. Losing
Redis does not lose business state (each service's DB is the source of truth), but unpublished facts are re-sent from outboxes
and not-yet-consumed events would have to be reconstructed – treat Redis as durable infrastructure, not a cache.
