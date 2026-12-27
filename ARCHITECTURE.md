# Architecture

## In short

Tomato Live is one FastAPI codebase with two jobs:

- The **API** answers requests.
- The **worker** does background work, such as finding riders and expiring offers.

**PostgreSQL** is the source of truth for orders and rider capacity. **Redis** holds fast-changing data, such as rider locations and the dispatch queue.

```mermaid
flowchart LR
    C[API clients] -->|requests| API[FastAPI]
    API -->|orders, users, payments| PG[(PostgreSQL)]
    API -->|locations, jobs| R[(Redis)]
    R -->|dispatch jobs| W[Worker]
    W -->|offers, order events| PG
    W -->|publish changes| R
    R -->|wake viewers| API
    API -->|SSE or Socket.IO| C
```

The worker can run as its own process (`python -m app.worker`) or inside the API (`RUN_WORKER_IN_API=true`).

## Folder layout

```
app/
  main.py        creates the app and connects the routes
  worker.py      runs the background jobs
  core/          config, database, Redis, security, errors, rate limits
  modules/
    auth/        accounts and login
    restaurants/ menus and stock
    memberships/ Plus plan
    orders/      order creation, status rules, ETA, OTP
    payments/    webhook and refunds
    dispatch/    queue, rider matching, offers
    riders/      location and online status
    tracking/    live updates
    support/     order questions and delay reasons
    reviews/     ratings
    admin/       audits
    eval/        test and demo accounts
migrations/      database changes (Alembic)
tests/           unit and integration tests
```

In most modules, `router` handles HTTP, `service` holds the rules and `repository` talks to the database. `schemas` describe request and response data, and `models` describe tables.

## Order life cycle

```mermaid
stateDiagram-v2
    [*] --> PLACED
    PLACED --> ACCEPTED : restaurant, after payment
    ACCEPTED --> READY : restaurant
    READY --> PICKED_UP : assigned rider
    PICKED_UP --> DELIVERED : rider with OTP
    PLACED --> CANCELLED
    ACCEPTED --> CANCELLED
    READY --> CANCELLED
    DELIVERED --> [*]
    CANCELLED --> [*]
```

- Payment has its own status: `PENDING`, `PAID`, `REFUND_PENDING`, `REFUNDED`.
- Assigning a rider does not change the order status. The order stays `READY` until pickup.
- Unpaid orders are cancelled after 15 minutes.

## How dispatch works

1. The order becomes `READY`. The API saves this in PostgreSQL, then adds a job to a Redis Stream.
2. The worker reads the job and searches Redis for riders within 5 km of the restaurant.
3. It keeps riders who are online and have a free slot and enough weight allowance.
4. It picks the nearest. On a tie, the one with fewer orders.
5. It reserves a slot and creates an offer that lasts 30 seconds.
6. If the rider accepts, the reservation becomes an active delivery.
7. If the rider declines or the offer expires, the slot is freed and the order is queued again.

If no rider is free, the worker retries with growing delays, up to 5 minutes. A newly free rider nearby can trigger an earlier retry. If the Redis job is lost, the worker finds the waiting order in PostgreSQL and queues it again.

## How live tracking works

1. Order changes write an **event row** in the same database transaction.
2. The worker publishes new events to Redis Pub/Sub.
3. The API wakes the people watching that order. A new rider location also wakes them.
4. The API reads the latest order and rider position, then sends them over SSE or Socket.IO.

Step 1 and 2 are the **outbox pattern**: a change is saved first and announced afterwards.

## Design choices

| Problem | Solution |
|---|---|
| Two workers overload the same rider | Row locks, a conditional update and database capacity limits |
| One order gets two pending offers | A unique index in PostgreSQL |
| A customer retries checkout | `Idempotency-Key` returns the first response (kept 48 hours) |
| Someone fakes a payment | HMAC signature over the timestamp and request body |
| The same payment event arrives twice | Each event ID is stored only once |
| Two customers buy the last portion | Dish rows are locked and stock is held until payment |
| A rider claims a delivery that did not happen | The customer's OTP is required (5 attempts) |
| A rider stops sending location | Marked offline after 60 seconds and pending offers are released |

One exception: with test mode on (`EVAL_ENABLED`), riders on test orders can finish a delivery without an OTP.

## Support answers

`POST /api/support/ask` reads the order, ETA and delay evidence, then builds a reply from fixed templates in English, Hindi or Hinglish. Delay reasons come from written rules.

An LLM (Groq or Cloudflare) can optionally suggest which lookups to run. It never sees order data and never writes the reply. The code already runs the lookups the reply needs, so the reply text is the same without the LLM.

## Current limits

- Payments, refunds and memberships are simulated.
- Distances are straight lines, with no road map. ETA multiplies them by 1.3 and assumes 22 km/h.
- Restaurant opening hours are stored but not enforced.
- A rider can carry at most two orders.
- Rate limiting is skipped if Redis cannot be reached.