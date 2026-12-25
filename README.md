# Tomato Live

[![CI](https://github.com/MayankKandpal03/tomato-live-dispatch/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/MayankKandpal03/tomato-live-dispatch/actions/workflows/ci.yml)

Tomato Live is a food delivery backend for a single city. The goal is to find a nearby rider when food is ready, prevent double assignment and show customers a live ETA.

**Available locally** · FastAPI serves orders, payments, rider dispatch, support, live tracking and interactive API docs. The [grading setup](#grading-setup) has been tested locally. A public host is still pending.

## Quick start

From the repository root, use Bash, OpenSSL, uv, Python 3 and Docker with Compose 2.24.4 or newer. uv manages the project's Python 3.13 environment.

```bash
uv sync --locked
bash scripts/setup_local.sh
docker compose up -d --build --wait
bash scripts/check_release.sh http://localhost:8000 --probes-only
```

The [Tomato frontend](https://github.com/MayankKandpal03/tomato-frontend) now runs separately. Use its Vite server for local development or the [combined deployment](#combined-deployment) for a single HTTPS origin. See the [interactive demo](#interactive-delivery-demo) to try a full mock delivery.

Open [Swagger UI](http://localhost:8000/docs) or download [OpenAPI](http://localhost:8000/openapi.json). [Health](http://localhost:8000/health) checks the process. [Readiness](http://localhost:8000/ready) checks the PostgreSQL migration revision, Redis and a dispatch heartbeat renewed after successful polls with a 12-second expiry. [Metrics](http://localhost:8000/metrics) exposes Prometheus counters for offer outcomes and support selection, active streams, latency histograms and Redis queue depth, pending messages and lag. Offer metrics reflect events observed by each gateway. Use the admin audit for authoritative counts.

Failed dispatch attempts and idle polls with unacknowledged messages leave the heartbeat to expire. A recovered worker renews it after successful processing or a poll with no pending work.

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

Browser tests for checkout and tracking live in the frontend repository. The default Python suite includes integration and race tests. It excludes `release` and external `live` checks. The release test builds a separate Compose project, verifies the non-root API process, restarts it, checks the migration head, stops the worker until readiness fails and checks recovery.

### Grading setup

Use a disposable host with its own database, Redis instance and JWT key. Keep the host awake, expose only an HTTPS reverse proxy to the loopback API, disable proxy access logs and allow unbuffered SSE. Use the setup steps above on that host. The [evaluation override](docker-compose.eval.yml) enables the actor hook and rate limiting, disables demo payments and passes the grading key as `WEBHOOK_SECRET` to both the API and worker. Keep the key from the brief in the host's secret settings as `EVAL_WEBHOOK_SECRET`. Anyone with this key can sign mock payments.

```bash
# Export EVAL_WEBHOOK_SECRET and PUBLIC_URL in the host environment.
docker compose -f docker-compose.yml -f docker-compose.eval.yml up -d --build --wait
bash scripts/check_release.sh "$PUBLIC_URL"
```

The default check writes one synthetic delivery. It verifies the four public pages, actor and offer fields, order replay, payment gating, signed payment, forgery and replay rejection, rider assignment, support facts, an SSE snapshot with ETA and final delivery. It needs no admin token. Use `--probes-only` for a read-only check of health, readiness, OpenAPI and Swagger. To test all three bonuses, export `BATCHING_ENABLED=true SURGE_ENABLED=true` before starting Compose and append `--check-bonuses` to the release check. CI exercises this path with a temporary key.

## Combined deployment

On an always-on Docker host, clone the frontend beside this checkout as `Tomato Frontend` or set `FRONTEND_PATH` to its absolute path. Point a DNS name at the host, allow inbound TCP 80 and 443, and set `SITE_ADDRESS` to the DNS name without a protocol. Start with a private environment and fresh volumes. Set `POSTGRES_PASSWORD` to a random hex string and supply independent private `JWT_SECRET` and `WEBHOOK_SECRET` values. The site overlay removes host bindings for the API and data services. Caddy serves the built frontend, passes through the API, Swagger, streaming and probes, and persists certificates.

```bash
docker compose -f docker-compose.yml -f docker-compose.site.yml up -d --build --wait
bash scripts/check_release.sh "https://$SITE_ADDRESS" --probes-only
```

On a separate evaluation host, export `EVAL_WEBHOOK_SECRET` from the brief and run the following instead. Never use evaluation credentials with real orders.

```bash
export BATCHING_ENABLED=true SURGE_ENABLED=true
docker compose -f docker-compose.yml -f docker-compose.eval.yml -f docker-compose.site.yml up -d --build --wait
bash scripts/check_release.sh "https://$SITE_ADDRESS" --check-bonuses
```

Append `--require-live-ai` to a delivery check to require provider-selected tools for both support intents. A cached provider selection can pass. Use the separate [live provider test](#support) to prove an uncached request. The public origin and live provider require host configuration. The local release test uses loopback.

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
| `location` | Update position, freshness and ETA. This event also carries ETA changes between pings. |
| `end` | Clear the position and close the stream after delivery or cancellation. |
| `error` | On expired credentials, authenticate again before reconnecting. |

A reconnect starts with a fresh snapshot. Use the Authorization header only. URL tokens are rejected. Heartbeat comments are connection checks. Ignore stale sequence numbers within a connection.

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

A status change on someone else's order returns 403 without revealing the current stage. Participants attempting an illegal transition receive 409. Invalid stored text containing a NUL character and numeric inputs outside database limits return 422. Errors use the `error` object documented in OpenAPI with `code`, `message`, `details` and `request_id`.

## Mock payment

`POST /api/payments/webhook` accepts `{"id":"evt_1","type":"payment.succeeded","data":{"order_id":"<uuid>","amount":36000}}`. Send `X-Signature: t=<unix seconds>,v1=<hex>`. Compute HMAC-SHA256 using WEBHOOK_SECRET over the timestamp, a dot and the original request bytes. Use the order's total in paise. Replays return 409 by default. Once paid, the owning restaurant can post ACCEPTED and then READY. Late and additional charges are refunded by the mock worker.

## Rider presence

Send the rider bearer to `POST /api/riders/{id}/location` every five seconds with `{"lat":28.61,"lng":77.2,"ts":1798000000}`. Device seconds are optional. Future timestamps are replaced by server receipt time. Older samples refresh presence without overwriting newer coordinates. Dispatch requires both a heartbeat and a usable GPS fix within 60 seconds. After acquiring the reservation locks, dispatch checks that the selected rider is still at the ranked location. If the rider moved, it rolls back and ranks again.

Send an authenticated `POST /api/riders/{id}/offline` with no body to end a shift. It removes the rider from search, releases pending reservations and wakes dispatch immediately. A worker also checks pending offers every second for silent riders and missed sign-offs. Accept checks freshness under lock, even before that worker runs. Already assigned deliveries stay assigned and ops receives a RIDER_OFFLINE event. A fresh ping restores availability.

## Dispatch and race checks

Run the API and worker together with Compose. On a single-process host, use `RUN_WORKER_IN_API=true docker compose up -d --build --wait api` with no separate worker running. Both modes dispatch from the queue outside HTTP requests. READY commits before enqueue. Each consumer searches fresh locations within 5 km, then reserves capacity in PostgreSQL. Equal distances prefer lower load. An offer lasts 30 seconds. Expiry or decline releases the slot and puts the previous rider on a 60-second cooldown. Lost messages are recovered from due READY orders. Each continuous rider shortage records one event and retries with capped backoff.

- `GET /api/riders/{id}/offers` returns `{"offers":[{"offer_id":"…","order_id":"…"}]}`.
- `POST /api/riders/{id}/offers/{offerId}/accept` or `/decline` takes no body. A retry of a successful accept returns 200. Late acceptance returns 409.
- Admins can replace a pending offer at `POST /api/admin/orders/{id}/reassign` and audit counts at `GET /api/admin/invariants`.

Local `pytest -q tests/integration/test_dispatch.py` exercised 40 dispatch attempts across five orders for a capacity-two rider, 50 parallel accepts of one offer, three expiry workers and a late accept. Two reservations, one assignment on replay, zero invariant violations.

`uv run pytest -q tests/integration/test_dispatch_races.py` also exercises a lost wakeup, interrupted reservation, expiry during a lock wait and two sets of 200 competing transitions. In the 300-READY stress test, 40 dispatchers reserved 200 distinct orders across 100 riders with two slots each. The remaining 100 orders stayed queued. The database audit reported zero violations.

## Live tracking and map

Sign in to the [frontend](https://github.com/MayankKandpal03/tomato-frontend) with the owning account or a bearer token, then select an order or enter its ID. Leaflet tiles need internet access. Tokens stay in memory.

- Send a bearer to `GET /api/orders/{id}/track` for SSE. Read `snapshot`, `status`, `location` and `end` events. Each carries current order information. ETA is in seconds. Reconnect for a fresh snapshot. A terminal order has no live coordinates.
- Connect Socket.IO at `/socket.io` using `{auth:{token},transports:["websocket"]}`. Emit `order:subscribe` with `{order_id}` and check the `{ok}` acknowledgement. Listen for the same event names prefixed with `order:`. Emit `order:unsubscribe` with the same ID. Riders can send `rider:location` and listen for `offer:new` and `offer:expired`. The offers endpoint remains authoritative.

The worker relays committed updates. Redis channels include the database number, so test pings and offers stay separate from application traffic. Viewers share batched assignment checks and refresh after a missed notification. Connected viewers receive missed status transitions in order. Recovered stages omit the old position and ETA. Location updates may be combined. Current estimates use the accepted pickup sequence and fresh position across order reads, support and tracking. `eta_at` is UTC.

A position older than 30 seconds is `stale`. A rider silent for 60 seconds is `offline`. If the position store cannot be read, an active assignment reports `stale: true`, `offline: null` and `rider: null`. Support cannot infer rider silence from a failed read.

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

# Prompt acceptance with time left for deliveries within two minutes
uv run python scripts/simulate.py --orders 300 --riders 100 --duration 85 --seed 7 --lat 29.62 --fast

# Bonus workload
EVAL_ENABLED=true RATE_LIMIT_ENABLED=true SURGE_ENABLED=true SURGE_WINDOW_SECONDS=1 BATCHING_ENABLED=true docker compose up -d --wait
uv run python scripts/simulate.py --orders 200 --riders 100 --duration 40 --seed 7 --lat 28.20 --fast --check-bonuses
```

Use `--fast` to accept promptly. Normal mode ignores about 10% of offers and attempts about 5% after the deadline. Each order has its own seeded sequence of responses, so the rider polling order cannot change these choices. Both modes verify payment forgery and replay rejection. The report measures `arrival_span_s` from the first and last server receipts. The requested arrival duration excludes the final 90-second drain limit.

`--check-bonuses` requires successful controlled deliveries before the random workload starts. One rider must accept two orders before pickup, reject an early stop and complete both deliveries. A second rider 6.1 km away must receive a surge offer after demand increases. Eleven simultaneous support requests must produce ten successes and one rate limit. These extra orders are outside the workload totals.

### Local results

Measured locally with 100 moving riders, separate Compose API and worker processes and capacity two. The bonus run went through the local frontend proxy. Counts use server timestamps from first creation through 120 seconds. All runs completed 20 tracking streams and reported zero invariant violations.

| Profile | Created by 120 s | Offered | Assigned | Delivered | Final delivered | Last delivery | First offer p50 / p95 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Prompt acceptance, 85 s input | 300 | 300 | 300 | 300 | 300 | 92.112 s | 103 / 204 ms |
| Standard, 120 s input | 300 | 294 | 250 | 224 | 300 | 194.357 s | 189 / 431 ms |
| Bonus, 40 s input | 200 | 200 | 200 | 200 | 200 | 44.861 s | 248 / 407 ms |

The standard run spanned 119.506 s between the first and last create. Riders ignored 38 offers and attempted 19 late accepts. All 57 offers expired and all late accepts were rejected. The run replayed 15 creates, rejected six forged payments and rejected 15 webhook replays. The final delivery count includes drain time. Public-host performance remains unverified.

## Optional matching and reviews

- `RATE_LIMIT_ENABLED=true` uses per-user Redis buckets and returns 429 with retry information. Payment callbacks are exempt.
- `SURGE_ENABLED=true` counts waiting pickups and free slots within the same geographic radius. At a ratio of 1.5 it widens the search to 8 km and groups up to `WORKER_CONCURRENCY` jobs for at most `SURGE_WINDOW_SECONDS` (default 1, maximum 2). Each match keeps its zone for that window. Older two-second waiting bands take priority. Matching shares capacity across zones and ranks pairs by distance, load and ID. View recent zones at `GET /api/admin/surge`. Prices and the acceptance deadline stay fixed.
- `BATCHING_ENABLED=true` can pair a second order before pickup. Pickups must be within 300 m, drops within 1.5 km, projected detour at most six minutes and the proposed rider must be the closest eligible rider. Acceptance rechecks the current distance against the radius recorded when the offer was made. Collect both orders in pickup order before delivering the first drop. Early stops return `409 ROUTE_OUT_OF_ORDER`. The stream reports `batched` and `stops_before_you`.
- After delivery the customer may `POST /api/orders/{id}/reviews` once per party with `{"kind":"rider","stars":5,"comment":"On time"}` or kind `restaurant`. GET the same path for permitted feedback. Aggregate scores are available at `/api/restaurants/{id}/rating` and `/api/riders/{id}/rating`.

The 200-order run recorded 13 route changes. The controlled checks completed a shared two-order route, rejected the second pickup before the first and returned 429 on the eleventh support request. With two waiting pickups, the worker offered a job to a rider 6.117 km away. The rider accepted and delivered it. Run `uv run pytest -q tests/integration/test_bonuses.py` for the corresponding rule and queue checks.

## Interactive delivery demo

Open [the client](http://127.0.0.1:5173/) after starting Vite to register or sign in as a customer, restaurant or rider. Admins use a privately seeded account. The app also accepts an evaluation token. Credentials stay in memory until sign-out or reload. Customers can load additional pages of restaurants without losing the selected shop. Customers enter items and prices directly, as in the API contract.

For a disposable local walkthrough after setup, run

```bash
EVAL_ENABLED=true DEMO_ENABLED=true docker compose up -d --build --wait
git clone https://github.com/MayankKandpal03/tomato-frontend.git "../Tomato Frontend"  # first time only
cd "../Tomato Frontend"
npm ci
npm run dev
```

Choose **Try a demo delivery**. As the customer, create an order, review the quote and choose **Pay in demo**. Switch to Restaurant, accept and mark ready. Switch to Rider, accept the offer and pick up. Check the customer's live map, deliver as the rider, then rate both parties as the customer.

The mock provider uses the same signed webhook and never moves money. The demo button and payment route require both flags. Keep `DEMO_ENABLED=false` for evaluation. Tracking works without either flag.

## Contract checks

The [OpenAPI document](http://127.0.0.1:8000/openapi.json) identifies the required `Idempotency-Key` and `X-Signature` headers. `tests/integration/test_contract.py` checks the required methods, grading hooks in evaluation mode, SSE and response fields. The actor hook stays disabled by default.
