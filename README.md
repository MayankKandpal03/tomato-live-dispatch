# Tomato Live

[![CI](https://github.com/MayankKandpal03/tomato-live-dispatch/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/MayankKandpal03/tomato-live-dispatch/actions/workflows/ci.yml)

Tomato Live is a food delivery backend for a single city. The goal is to find a nearby rider when food is ready, prevent double assignment and show customers a live ETA.

**Available locally** · FastAPI serves orders, payments, rider dispatch, support, live tracking, a map and interactive API docs. Deployment is deferred.

## Quick start

From the repository root, use Bash, OpenSSL, uv, Python 3 and Docker with Compose 2.24.4 or newer. uv manages the project's Python 3.13 environment.

```bash
uv sync --locked
bash scripts/setup_local.sh
docker compose up -d --build --wait
bash scripts/check_release.sh http://localhost:8000
```

Open [Tomato Live](http://localhost:8000/) for the role-based app or the [standalone map](http://localhost:8000/demo/) for read-only tracking. See the [local demo instructions](#interactive-delivery-demo) to try a full mock delivery.

Open [Swagger UI](http://localhost:8000/docs) or download [OpenAPI](http://localhost:8000/openapi.json). [Health](http://localhost:8000/health) checks the process. [Readiness](http://localhost:8000/ready) checks the PostgreSQL migration revision, Redis and a dispatch heartbeat renewed after successful polls with a 12-second expiry. [Metrics](http://localhost:8000/metrics) exposes Prometheus counters for offer outcomes and support selection, active streams, latency histograms and Redis queue depth, pending messages and lag. Offer metrics reflect events observed by each gateway. Use the admin audit for authoritative counts.

```text
localhost:8000 → Uvicorn / FastAPI → PostgreSQL 18
                                  → Redis 7.4
```

Setup creates a private `.env` only if missing, starts the data services and migrates the isolated test database. Compose runs `alembic upgrade head` against the application database before starting the API from the same image. An exited migration container with code 0 is expected. `docker compose down` keeps the data volumes. Keep the matching `.env` for the next start.

## Configuration

Use [.env.example](.env.example) for the full settings list. The helper expects the local URL format it generates, with hexadecimal passwords. If you change a host port, update both corresponding URLs too. Keep credentials out of Git.

<!-- UPDATED: Distinguish container settings from direct runs. -->
Compose builds internal PostgreSQL and Redis URLs for the API, worker and migration containers. It passes only the settings listed under `x-app.environment` in [docker-compose.yml](docker-compose.yml). Other application settings in `.env.example` apply when you run the app directly.

| Setting | Local use |
|---|---|
| `POSTGRES_PASSWORD`, `POSTGRES_PORT`, `REDIS_PORT` | Generated password and loopback ports 55432 and 56379 |
| `DATABASE_URL`, `REDIS_URL` | Host connections to the `tomato` database and role, and Redis DB 0. Containers connect directly to `postgres` and `redis`. |
| `TEST_DATABASE_URL`, `TEST_REDIS_URL` | Separate `tomato_test` database and role, and Redis DB 15 |
| `JWT_SECRET`, `WEBHOOK_SECRET` | Independent random values. Generate fresh secrets per deployment. |
| `EVAL_ENABLED`, `CORS_ORIGINS` | Evaluation off, browser allow-list empty |

## Verification

After setup, run the same checks as CI.

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy app
uv run pytest -q
uv run pytest -q -m release tests/integration/test_release.py
```

Run `node --test tests/checkout.mjs` with Node 22.12+ to check checkout pagination, including closed pages. The default Python suite includes integration and race tests. It excludes `release` and external `live` checks. The release test builds a separate Compose project, verifies the non-root API process, restarts it, checks the migration head, stops the worker until readiness fails and checks recovery.

For a public release, keep the host awake and forward only HTTPS traffic to the loopback API. Disable proxy access logs (for nginx, set `access_log off;` in the server block). Uvicorn access logging is disabled in the image. Keep both data ports private. Run `bash scripts/check_release.sh "$PUBLIC_URL"` with the HTTPS origin. The check requires direct 200 responses with valid probe, schema and Swagger content.

## How dispatch works

The order API commits the READY transition before waking a separate dispatch worker. Redis ranks nearby riders. PostgreSQL reserves capacity and enforces one live offer per order. A rider has 30 seconds to accept. An expired offer releases its reservation and the worker tries another rider.

## Customer tracking contract

Use a customer token for an order owned by that customer. Treat identifiers and coordinates in examples as illustrative.

### Server-sent events

Send `GET /api/orders/{order_id}/track` with `Authorization: Bearer <access_token>` and `Accept: text/event-stream`.

| Event | Expected client behavior |
|---|---|
| `snapshot` | Initialize the order, position if available, and ETA. |
| `status` | Update the order state. |
| `location` | Update the rider marker, age of the position and ETA in seconds. |
| `end` | Clear the position and close the stream after delivery or cancellation. |
| `error` | On expired credentials, authenticate again before reconnecting. |

A reconnect starts with a fresh snapshot. Heartbeat comments are connection checks. Ignore stale sequence numbers within a connection.

### Socket.IO

Connect to `/socket.io` with the WebSocket transport and pass the bearer token value in the connection's `auth.token` field. Emit `order:subscribe` with `{"order_id":"<uuid>"}`. Wait for a successful acknowledgment before displaying updates. Listen for `order:snapshot`, `order:status` and `order:location`. Clear the marker on a terminal status. Emit `order:unsubscribe` with the same order ID when leaving.

## Identity

Register at `POST /api/auth/register` with email, password (8–256 characters), name and role. A customer can supply home_lat and home_lng, a rider can supply capacity (1–5), and a restaurant needs lat and lng. Login at `POST /api/auth/login` with email and password. Send the returned access_token as a Bearer token to `GET /api/auth/me`. To seed an administrator privately, set ADMIN_EMAIL and ADMIN_PASSWORD and run `uv run python -m scripts.seed_admin`.

Only enable `EVAL_ENABLED=true` in a disposable evaluation environment. `POST /api/eval/actors` accepts `{"riders":2,"restaurants":1,"customers":1,"near":{"lat":28.61,"lng":77.2},"rider_capacity":2}`. Each response array contains id and token, plus capacity for riders. Evaluation tokens last 24 hours. Riders must ping before dispatch.

## Order checkout

All money is integer paise. Browse `GET /api/restaurants` and send a customer token to `POST /api/orders/quote`, then `POST /api/orders` with the same JSON and an `Idempotency-Key` header.

```json
{"restaurant_id":"<uuid>","items":[{"name":"Roll","quantity":2,"price":18000}],"drop":{"lat":28.61,"lng":77.2}}
```

Standard delivery costs ₹30 for the first 5 km. A 30-day Plus demo waives that amount. Each additional started kilometre costs ₹10. Use `POST /api/memberships/activate` with an idempotency key to activate Plus. Evaluation customers receive this term automatically.

Creation returns a frozen 201 receipt for 48 hours. Read the current state at `GET /api/orders/{id}`. Check `GET /api/orders/{id}/cancellation-policy` before posting `{"status":"CANCELLED"}` to `/api/orders/{id}/status`. Customers can cancel PLACED. The owning restaurant or admin can cancel until pickup. A separate worker expires unpaid orders after 15 minutes outside evaluation.

## Mock payment

`POST /api/payments/webhook` accepts `{"id":"evt_1","type":"payment.succeeded","data":{"order_id":"<uuid>","amount":36000}}`. Send `X-Signature: t=<unix seconds>,v1=<hex>`. Compute HMAC-SHA256 using WEBHOOK_SECRET over the timestamp, a dot and the original request bytes. Use the order's total in paise. Replays return 409 by default. Once paid, the owning restaurant can post ACCEPTED and then READY. Late and additional charges are refunded by the mock worker.

## Rider presence

Send the rider bearer to `POST /api/riders/{id}/location` every five seconds with `{"lat":28.61,"lng":77.2,"ts":1798000000}`. Device seconds are optional. Older samples refresh presence without overwriting newer coordinates. Dispatch excludes riders after 60 seconds of silence. A fresh ping brings them back.

## Dispatch and race checks

Run the API and worker together with Compose. On a single-process host, use `RUN_WORKER_IN_API=true docker compose up -d --build --wait api` with no separate worker running. Both modes dispatch from the queue outside HTTP requests. READY commits before enqueue. Each consumer searches fresh locations within 5 km, then reserves capacity in PostgreSQL. Equal distances prefer lower load. An offer lasts 30 seconds. Expiry or decline releases the slot and puts the previous rider on a 60-second cooldown. Lost messages are recovered from due READY orders. Each continuous rider shortage records one event and retries with capped backoff.

- `GET /api/riders/{id}/offers` returns `{"offers":[{"offer_id":"…","order_id":"…"}]}`.
- `POST /api/riders/{id}/offers/{offerId}/accept` or `/decline` takes no body. A retry of a successful accept returns 200. Late acceptance returns 409.
- Admins can replace a pending offer at `POST /api/admin/orders/{id}/reassign` and audit counts at `GET /api/admin/invariants`.

Local `pytest -q tests/integration/test_dispatch.py` exercised 40 dispatch attempts across five orders for a capacity-two rider, 50 parallel accepts of one offer, three expiry workers and a late accept. Two reservations, one assignment on replay, zero invariant violations.

`uv run pytest -q tests/integration/test_dispatch_races.py` also exercises a lost wakeup, interrupted reservation, expiry during a lock wait and two sets of 200 competing transitions. In the 300-READY stress test, 40 dispatchers reserved 200 distinct orders across 100 riders with two slots each. The remaining 100 orders stayed queued. The database audit reported zero violations.

## Live tracking and map

Open [the map](http://127.0.0.1:8000/demo/) with an order ID and the owning customer's JWT. Leaflet tiles need internet access. The demo keeps credentials in memory.

- Send a bearer to `GET /api/orders/{id}/track` for SSE. Read `snapshot`, `status`, `location` and `end` events. Each carries current order information. ETA is in seconds. Reconnect for a fresh snapshot. A terminal order has no live coordinates.
- Connect Socket.IO at `/socket.io` using `{auth:{token},transports:["websocket"]}`. Emit `order:subscribe` with `{order_id}` and check the `{ok}` acknowledgement. Listen for the same event names prefixed with `order:`. Emit `order:unsubscribe` with the same ID. Riders can send `rider:location` and listen for `offer:new` and `offer:expired`. The offers endpoint remains authoritative.

The worker relays committed updates. Pings publish a rider ID from Redis. Viewers share batched assignment checks and refresh after a missed notification. Connected viewers receive missed status transitions in order. Recovered stages omit the old position and ETA. Location updates may be combined. Current estimates use the same route and fresh position across order reads, support and tracking. `eta_at` is UTC. A position older than 30 seconds is `stale`. A rider silent for 60 seconds is `offline`.

## Support

`POST /api/support/ask` takes `{"question":"Why is my order late?","order_id":"…"}`. Customers may omit the ID to select their latest active order. Admins must supply it. The worker classifies delays after a five-minute grace period and retains earlier batch drops as evidence. The service handles order questions in English, Hindi and Hinglish. Admins see counts and examples at `GET /api/admin/delays`.

Without credentials the endpoint runs local order, ETA and delay tools and returns `fallback: true`. For optional [Cloudflare Workers AI](https://developers.cloudflare.com/workers-ai/models/gpt-oss-20b/), set `LLM_PROVIDER=cloudflare`, `CLOUDFLARE_ACCOUNT_ID` and `LLM_API_KEY` privately. The adapter sends a generic intent and locale, validates tool calls and caches selections. Order data is always refreshed. A shared daily guard limits requests. Provider errors use the local path. Concurrent misses for the same intent and language share one selection per process. The local database allows 160 uncached reservations per UTC day. Provider capacity may be lower. A timeout, quota refusal or invalid response falls back to local tools.

To verify live inference, use a free account with [Workers AI access](https://developers.cloudflare.com/workers-ai/configuration/open-ai-compatibility/). Set the three private variables above in the shell or ignored `.env`. Leave `LLM_MODEL` empty for the configured model. After local setup run `uv run pytest -q -m live tests/live/test_provider.py -rs`. It uses two synthetic order questions, checks validated provider calls and current facts, and may consume quota. Missing configuration skips the test. Treat only a pass as live evidence. Normal tests and simulation require no provider calls. Check `support_provider_choices_total`, `support_provider_seconds`, `support_provider_tokens_total` and `support_answers_total` on an enabled API. Token totals depend on usage reported by the provider.

## Local simulator

Use a disposable local instance with `EVAL_ENABLED=true`. Supply the same private `WEBHOOK_SECRET` and an `ADMIN_TOKEN`, or set `ADMIN_EMAIL` and `ADMIN_PASSWORD` and run `uv run python -m scripts.seed_admin`. The driver never prints tokens. Use different `--lat` values for back-to-back runs so previously online riders cannot receive new test offers.

```bash
uv run python scripts/simulate.py --orders 200 --riders 100 --duration 120

# Standard workload
EVAL_ENABLED=true RATE_LIMIT_ENABLED=true SURGE_ENABLED=false BATCHING_ENABLED=false docker compose up -d --build --wait
uv run python scripts/simulate.py --orders 300 --riders 100 --duration 120 --seed 7 --lat 28.77

# Bonus workload
EVAL_ENABLED=true RATE_LIMIT_ENABLED=true SURGE_ENABLED=true SURGE_WINDOW_SECONDS=1 BATCHING_ENABLED=true docker compose up -d --wait
uv run python scripts/simulate.py --orders 200 --riders 100 --duration 40 --seed 7 --lat 28.20 --fast
```

For a quick check, add `--fast` to accept promptly. Normal mode also ignores some offers, tries late acceptance and checks for webhook forgery and replay. Arrival duration excludes the final 90-second drain limit. The report uses server timestamps from the admin audit.

### Local results

Measured on [93fc58a](https://github.com/MayankKandpal03/tomato-live-dispatch/commit/93fc58a) with separate API and worker containers. The two profiles use different arrival rates and simulated response times. Acceptance includes rider polling and the scripted delay.

| Profile | Paid, assigned and delivered | READY to first offer p50 / p95 | Offer to acceptance p50 / p95 | SSE streams ended | Invariant violations |
|---|---:|---:|---:|---:|---:|
| Standard | 300/300 | 51 / 130 ms | 11.791 / 19.697 s | 20/20 | 0 |
| Bonus | 200/200 | 146 / 244 ms | 1.587 / 2.467 s | 20/20 | 0 |

The standard run re-dispatched 53 expired offers and rejected 14 late accepts. The bonus run re-dispatched 21 changed routes. Across both runs the API collapsed 25 duplicate creates, rejected 10 forged webhooks and rejected 25 webhook replays. SSE delivered 124 and 189 events respectively. All 62 checks of ETA while approaching a stop passed.

One additional standard run timed out at 298/300. Both outstanding orders received initial offers within 145 ms. After repeated 30-second expiries the worker kept offering them to other riders. The simulator stops polling when its drain limit expires. A fixed seed does not determine which simulated rider receives each offer.

## Optional matching and reviews

- `RATE_LIMIT_ENABLED=true` uses per-user Redis buckets and returns 429 with retry information. Payment callbacks are exempt.
- `SURGE_ENABLED=true` counts waiting pickups and free slots within the same geographic radius. At a ratio of 1.5 it widens the search to 8 km and groups up to `WORKER_CONCURRENCY` jobs for at most `SURGE_WINDOW_SECONDS` (default 1, maximum 2). Each match keeps its zone for that window. Older two-second waiting bands take priority. Matching shares capacity across zones and ranks pairs by distance, load and ID. View recent zones at `GET /api/admin/surge`. Prices and the acceptance deadline stay fixed.
- `BATCHING_ENABLED=true` can pair a second order before pickup. Pickups must be within 300 m, drops within 1.5 km, projected detour at most six minutes and rider distance within 200 m of the closest eligible rider. Acceptance rechecks distance limits. Collect both orders in pickup order before delivering the first drop. Early stops return `409 ROUTE_OUT_OF_ORDER`. The stream reports `batched` and `stops_before_you`.
- After delivery the customer may `POST /api/orders/{id}/reviews` once per party with `{"kind":"rider","stars":5,"comment":"On time"}` or kind `restaurant`. GET the same path for permitted feedback. Aggregate scores are available at `/api/restaurants/{id}/rating` and `/api/riders/{id}/rating`.

The 200-order run had enough supply to stay in the normal zone. The bonus run re-dispatched every proposed pair. A separate local API check completed a two-order route, rejected three early stops and returned 429 on the eleventh immediate support request. With two waiting pickups and one capacity-two rider 6.117 km away, the worker created both surge offers in 1.132 and 1.172 seconds, each with a 30-second deadline. Run `uv run pytest -q tests/integration/test_bonuses.py` for the corresponding rule and queue checks.

## Interactive delivery demo

Open [Tomato Live](http://127.0.0.1:8000/) to register or sign in as a customer, restaurant or rider. Admins use a privately seeded account. The app also accepts an evaluation token. Credentials stay in memory until sign-out or reload. Customers can load additional pages of restaurants without losing the selected shop. Customers enter items and prices directly, as in the API contract.

For a disposable local walkthrough after setup, run

```bash
EVAL_ENABLED=true DEMO_ENABLED=true docker compose up -d --build --wait
```

Choose **Try a demo delivery**. As the customer, create an order, review the quote and choose **Pay in demo**. Switch to Restaurant, accept and mark ready. Switch to Rider, accept the offer and pick up. Check the customer's live map, deliver as the rider, then rate both parties as the customer.

The mock provider uses the same signed webhook and never moves money. The demo button and payment route require both flags. Keep `DEMO_ENABLED=false` for evaluation. The separate [tracking page](http://127.0.0.1:8000/demo/) is available independently.

## Contract checks

The [OpenAPI document](http://127.0.0.1:8000/openapi.json) identifies the required `Idempotency-Key` and `X-Signature` headers. `tests/integration/test_contract.py` checks the required methods, grading hooks in evaluation mode, SSE and response fields. The actor hook stays disabled by default.
