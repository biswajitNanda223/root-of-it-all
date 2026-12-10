# Event catalogue

All events share one envelope (`shop_common.events.Event`):

| Field | Meaning |
|---|---|
| `id` | unique id; consumers dedupe on it (inbox) |
| `type` | `order.placed`, … (past tense: a fact) |
| `ts` | UTC time of the fact |
| `producer` | service that emitted it |
| `correlation_id` | the whole business transaction = the originating HTTP `X-Request-ID` |
| `causation_id` | the event that directly caused this one → reconstruct the causal chain |
| `data` | typed payload (validated by the pydantic models below) |

Transport: Redis stream `shop:events` (one entry per event, fields `type` + `data`); dead letters in `shop:events:dlq`
(`+ group, error, deliveries`). Each service reads with its own **consumer group**; replicas of a service share it.

| Event | Producer | Consumers | Payload | Reaction |
|---|---|---|---|---|
| `order.placed` | orders | inventory, notifications | `order_id, customer_id, payment_method, lines[sku,qty]` | inventory reserves all-or-nothing |
| `inventory.reserved` | inventory | payments, orders, notifications | `order_id, customer_id, payment_method, total, lines[sku,qty,unit_price]` | orders → `reserved` (sets total); payments charges |
| `inventory.rejected` | inventory | orders, notifications | `order_id, reason` (`out_of_stock:SKU`, `unknown_sku:SKU`) | orders → `cancelled` |
| `payment.succeeded` | payments | orders, notifications | `order_id, payment_id, amount` | orders → `confirmed` |
| `payment.failed` | payments | orders, notifications | `order_id, reason` (`card_declined`, `limit_exceeded`, `psp_unavailable`) | orders → `cancelled` |
| `order.confirmed` | orders | notifications | `order_id` | customer email (simulated) |
| `order.cancelled` | orders | inventory, notifications | `order_id, reason` | inventory releases (compensation) |
| `inventory.released` | inventory | notifications | `order_id` | recorded in the timeline |

## Compatibility rules
* Add fields as **optional**; never rename/remove a field of a published event (consumers may be mid-deploy).
* Breaking change ⇒ new event type (`order.placed.v2`) and run both until every consumer migrated.
* Handlers must tolerate unknown fields (pydantic `extra` default) and duplicates (inbox) and reordering (state machine).

## Order state machine (orders service)
```mermaid
stateDiagram-v2
    [*] --> pending: POST /orders
    pending --> reserved: inventory.reserved
    pending --> cancelled: inventory.rejected
    reserved --> confirmed: payment.succeeded
    reserved --> cancelled: payment.failed
    confirmed --> [*]
    cancelled --> [*]
```
Any event that would cause a transition not in the table is ignored (late or reordered delivery is harmless).
