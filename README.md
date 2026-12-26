# Tomato Live

[![CI](https://github.com/MayankKandpal03/tomato-live-dispatch/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/MayankKandpal03/tomato-live-dispatch/actions/workflows/ci.yml)

Tomato Live handles food delivery in one city. Restaurants accept paid orders, nearby riders receive time-limited offers, and customers track their delivery and ask about delays. PostgreSQL owns order state and rider capacity. Redis handles location search, dispatch jobs and live updates.

[Frontend repository](https://github.com/MayankKandpal03/tomato-frontend) · [Try a delivery](#interactive-delivery-demo) · [Reading guide](#reading-guide) · [API contract](#api-contract) · [Grading setup](#grading-setup) · [Load test results](#local-results)

The API, worker and browser client have been tested together locally. Public hosting and live AI provider access remain unverified.

## Quick start

Use Bash, OpenSSL, uv, Python 3 and Docker with Compose 2.24.4 or newer. uv manages the project's Python 3.13 environment. Skip the first two commands if you are already in the backend checkout.

```bash
git clone https://github.com/MayankKandpal03/tomato-live-dispatch.git Tomato
cd Tomato
uv sync --locked
bash scripts/setup_local.sh
docker compose up -d --build --wait
bash scripts/check_release.sh http://127.0.0.1:8000 --probes-only
```

Expect four HTTP 200 checks. Open [Swagger UI](http://127.0.0.1:8000/docs) or [OpenAPI JSON](http://127.0.0.1:8000/openapi.json). A 404 at the API root is expected. The [web client](#interactive-delivery-demo) runs on port 5173 during development.

Setup creates a private `.env` only if missing, starts the data services and migrates the isolated test database. Compose runs `alembic upgrade head` against the application database before starting the API and worker. An exited migration container with code 0 is expected. `docker compose down` keeps the data volumes. Keep the matching `.env` for the next start.

## Interactive delivery demo

After setup, use a disposable local database and Node 24. From the backend directory, start the demo API and the [React client](https://github.com/MayankKandpal03/tomato-frontend#try-an-order). Skip the clone if the sibling checkout already exists.

```bash
EVAL_ENABLED=true DEMO_ENABLED=true docker compose up -d --build --wait
git clone https://github.com/MayankKandpal03/tomato-frontend.git "../Tomato Frontend"
cd "../Tomato Frontend"
npm ci
npm run dev
```

1. Visit the [client](http://localhost:5173/) and choose **Try a demo delivery**. The client creates one customer, restaurant and rider. The rider uses simulated coordinates.
2. As **Customer**, choose **New order**, review the quote, place the order and select **Pay in demo**. The mock provider signs a webhook. No money moves.
3. As **Restaurant**, accept the order and mark it ready. Switch to **Rider** and accept the offer within 30 seconds.
4. Pick up the order, check the **Customer** map and ETA, then finish as **Rider**. The customer can now review both parties.

Reloading clears the session. To leave demo mode, run `EVAL_ENABLED=false DEMO_ENABLED=false docker compose up -d --wait` from the backend directory. This hides the test routes and retains the data.

## Reading guide

Start with the [browser walkthrough](https://github.com/MayankKandpal03/tomato-frontend#try-an-order). Follow one order ID through [the browser test](https://github.com/MayankKandpal03/tomato-frontend/blob/main/tests/checkout.spec.ts) and `check_delivery` in [the API simulator](scripts/simulate.py). Both tell the same story from different callers.

```mermaid
flowchart LR
    UI[React client] -->|HTTP requests| API[FastAPI]
    API -->|Orders and payments| PG[(PostgreSQL)]
    API -->|READY after commit| Q[Redis Stream]
    Q --> W[Dispatch worker]
    UI -->|Rider pings| API
    API -->|Positions| GEO[Redis GEO]
    W -->|Nearby riders| GEO
    W -->|Offers and capacity| PG
    W -->|Committed changes| BUS[Redis Pub/Sub]
    GEO -->|Position updates| BUS
    BUS -->|Wake viewers| API
    API -->|SSE with status and ETA| UI
```

In each backend module, start with the router to find the handler. Read the schema for the request shape, the service for decisions, and the repository and models for the database rules. Open the matching test when a rule is unclear.

| Step | Read in order | Question to answer |
|---|---|---|
| 1. Startup | [Compose](docker-compose.yml) → [API factory](app/main.py) → [worker](app/worker.py) → [browser entry](https://github.com/MayankKandpal03/tomato-frontend/blob/main/src/main.tsx) | What starts, and why can health pass while readiness fails? |
| 2. Identity | [Sign in](https://github.com/MayankKandpal03/tomato-frontend/blob/main/src/Auth.tsx) → [HTTP client](https://github.com/MayankKandpal03/tomato-frontend/blob/main/src/api.ts) → [auth](app/modules/auth) → [evaluation](app/modules/eval) | How does the server identify a customer, kitchen, rider or admin? |
| 3. Checkout | [Checkout](https://github.com/MayankKandpal03/tomato-frontend/blob/main/src/Checkout.tsx) → [restaurants](app/modules/restaurants) → [memberships](app/modules/memberships) → [pricing](app/modules/orders/pricing.py) → [order service](app/modules/orders/service.py) → [key claim](app/modules/orders/repository.py) | Why does a retry return the original total and status? |
| 4. Payment and stages | [Signature](app/modules/payments/signature.py) → [payment service](app/modules/payments/service.py) → [transition rules](app/modules/orders/state_machine.py) → [cancellation](app/modules/orders/cancellation.py) | Why can a paid order still be `PLACED`? |
| 5. Availability | [Rider view](https://github.com/MayankKandpal03/tomato-frontend/blob/main/src/Rider.tsx) → [location store](app/modules/riders/location_store.py) → [offline jobs](app/modules/riders/jobs.py) | How do a stale fix, silent rider and explicit sign-off differ? |
| 6. Dispatch | [Order router](app/modules/orders/router.py) → [queue](app/modules/dispatch/queue.py) → [matcher](app/modules/dispatch/matcher.py) → [routing](app/modules/dispatch/routing.py) | Which rider gets the offer, and what recovers a missed queue write? |
| 7. Assignment | [Reservation SQL](app/modules/dispatch/repository.py) → [acceptance](app/modules/dispatch/service.py) → [offer indexes](app/modules/dispatch/models.py) → [race tests](tests/integration/test_dispatch_races.py) | What prevents two winners or excess rider load? |
| 8. Tracking | [Relay](app/modules/tracking/hub.py) → [frames](app/modules/tracking/service.py) → [ETA](app/modules/orders/eta.py) → [SSE](app/modules/tracking/sse.py) → [browser stream](https://github.com/MayankKandpal03/tomato-frontend/blob/main/src/Tracking.tsx) | Which updates change the ETA, and when must the rider marker disappear? |
| 9. Support | [Question handling](app/modules/support/service.py) → [order tools](app/modules/support/tools.py) → [delay reasons](app/modules/support/delay_classifier.py) → [provider](app/modules/support/llm_client.py) | How does the answer stay grounded if the provider is unavailable? |
| 10. Completion and operations | [Order actions](https://github.com/MayankKandpal03/tomato-frontend/blob/main/src/OrderDetail.tsx) → [reviews](app/modules/reviews) → [admin audit](app/modules/admin/repository.py) → [release checks](scripts/check_release.sh) | When is capacity released, who can review, and how is correctness measured? |

For a final check, explain what happens if a customer retries checkout, a provider repeats the payment and a rider goes offline before accepting. Compare your answers with the [order](tests/integration/test_orders.py), [payment](tests/integration/test_payments.py) and [dispatch](tests/integration/test_dispatch.py) tests.

## Configuration

Use [.env.example](.env.example) for the full settings list. The helper expects the local URL format it generates, with hexadecimal passwords. If you change a host port, update both corresponding URLs too. Keep credentials out of Git.

Compose builds internal PostgreSQL 18 and Redis 7.4 URLs for the API, worker and migration containers. It passes only the settings listed under `x-app.environment` in [docker-compose.yml](docker-compose.yml). Other application settings in `.env.example` apply when you run the app directly.

| Setting | Local use |
|---|---|
| `POSTGRES_PASSWORD`, `POSTGRES_PORT`, `REDIS_PORT` | Generated password and loopback ports 55432 and 56379 |
| `DATABASE_URL`, `REDIS_URL` | Host connections to the `tomato` database and role, and Redis DB 0. Containers connect directly to `postgres` and `redis`. |
| `TEST_DATABASE_URL`, `TEST_REDIS_URL` | Separate `tomato_test` database and role, and Redis DB 15 |
| `JWT_SECRET`, `WEBHOOK_SECRET` | Independent random values. Generate fresh secrets per deployment. |
| `EVAL_ENABLED`, `DEMO_ENABLED` | Both default to false. Evaluation exposes actor creation. Both flags together expose demo payment. |
| `CORS_ORIGINS` | Empty by default. Both Vite and the [site gateway](#combined-deployment) proxy API calls on the browser's origin. |
| `RATE_LIMIT_ENABLED`, `SURGE_ENABLED`, `BATCHING_ENABLED` | Rate limiting on, surge and batching off |

## Verification

After setup, run the Python checks from the backend directory.

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy app
uv run pytest -q
uv run pytest -q -m release tests/integration/test_release.py
```

[Browser tests](https://github.com/MayankKandpal03/tomato-frontend#verification) cover checkout and tracking. The default Python suite includes integration and race tests. It excludes `release` and external `live` checks. The release test builds a separate Compose project, verifies the non-root API process, restarts it, checks the migration head, stops the worker until readiness fails and checks recovery.

To reproduce the CI delivery check locally, start with a disposable stack and a temporary key. This command creates test data. It enables the actor hook and keeps the demo payment route disabled.

```bash
export EVAL_WEBHOOK_SECRET="$(openssl rand -hex 24)"
export BATCHING_ENABLED=true SURGE_ENABLED=true
docker compose -f docker-compose.yml -f docker-compose.eval.yml up -d --build --wait
bash scripts/check_release.sh http://127.0.0.1:8000 --check-bonuses
```

The command checks a paid delivery, two orders on one route, surge and rate limiting. Use a fresh shell for the next profile so exported settings stay isolated.

### Grading setup

Use a disposable host with its own database, Redis instance and JWT key. Keep the host awake, expose only an HTTPS reverse proxy to the loopback API, disable proxy access logs and allow unbuffered SSE. Use the setup steps above on that host. The [evaluation override](docker-compose.eval.yml) enables the actor hook and rate limiting, disables demo payments and passes the grading key as `WEBHOOK_SECRET` to both the API and worker. Keep the key from the brief in the host's secret settings as `EVAL_WEBHOOK_SECRET`. Anyone with this key can sign mock payments.

```bash
# Export EVAL_WEBHOOK_SECRET and PUBLIC_URL in the host environment.
docker compose -f docker-compose.yml -f docker-compose.eval.yml up -d --build --wait
bash scripts/check_release.sh "$PUBLIC_URL"
```

The default check writes one synthetic delivery. Pass only the origin in `PUBLIC_URL`, without a path or query string. It verifies the four public pages, actor and offer fields, order replay, payment gating, signed payment, forgery and replay rejection, rider assignment, support facts, an SSE snapshot with ETA and final delivery. It needs no admin token. Use `--probes-only` for a read-only check of health, readiness, OpenAPI and Swagger. To test all three bonuses, export `BATCHING_ENABLED=true SURGE_ENABLED=true` before starting Compose and append `--check-bonuses` to the release check. CI exercises this path with a temporary key.

## Combined deployment

On an always-on Docker host, clone the [frontend](https://github.com/MayankKandpal03/tomato-frontend) beside this checkout as `Tomato Frontend` or set `FRONTEND_PATH` to its absolute path. Point a DNS name at the host, allow inbound TCP 80 and 443, and export `SITE_ADDRESS` as the DNS name without a protocol. Start with a private environment and fresh volumes. Set `POSTGRES_PASSWORD` to a random hex string and supply independent private `JWT_SECRET` and `WEBHOOK_SECRET` values. The site overlay removes host bindings for the API and data services. Caddy serves the built frontend, passes through the API, Swagger, streaming and probes, and persists certificates.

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

## API contract

Use JSON and `Authorization: Bearer <access_token>` for signed-in requests. Replace path variables with UUIDs. The [contract tests](tests/integration/test_contract.py) check methods, headers, response fields and the SSE media type against FastAPI's generated OpenAPI schema.

| Action | Method and path | Caller and result |
|---|---|---|
| Create test accounts | `POST /api/eval/actors` | Evaluation only. Returns role-specific IDs and JWTs. |
| Create an order | `POST /api/orders` | Customer with `Idempotency-Key`. The 201 receipt includes `id`, `status` and `total`. |
| Confirm payment | `POST /api/payments/webhook` | Provider with `X-Signature`. A valid charge sets `payment_status` to `PAID`. |
| Change stage | `POST /api/orders/{order_id}/status` | An authorized participant sends a target such as `{"status":"READY"}`. |
| Report position | `POST /api/riders/{id}/location` | The rider sends coordinates to become eligible. |
| End a shift | `POST /api/riders/{id}/offline` | The rider releases pending offers and receives `{"online":false}`. |
| List pending offers | `GET /api/riders/{id}/offers` | The rider receives `{"offers":[{"offer_id":"<uuid>","order_id":"<uuid>"}]}`. |
| Accept an offer | `POST /api/riders/{id}/offers/{offerId}/accept` | The offered rider receives `{"order_id":"<uuid>"}`. No body required. |
| Read an order | `GET /api/orders/{order_id}` | Customer, restaurant, assigned rider or admin. Returns the current order and ETA. |
| Follow delivery | `GET /api/orders/{id}/track` | Owning customer or admin. Streams [server-sent events](#server-sent-events). |
| Ask about an order | `POST /api/support/ask` | Owning customer or admin. Returns an answer and the tools used. |

**Order stages** follow `PLACED → ACCEPTED → READY → PICKED_UP → DELIVERED`. The restaurant performs the first two transitions after payment. Accepting a rider offer sets the assignment while the order stays `READY`. The assigned rider performs pickup and delivery. Admins can perform legal transitions under the same payment and assignment checks.

## Identity

Register at `POST /api/auth/register` with `email`, `password` (8–256 characters), `name` and `role`. A `customer` can supply `home_lat` and `home_lng`, a `rider` can supply `capacity` (1–5), and a `restaurant` needs `lat` and `lng`. Log in at `POST /api/auth/login` with email and password. Send the returned `access_token` as a bearer token to `GET /api/auth/me`.

Admins cannot register through the public API. After migrations, set `ADMIN_EMAIL` and `ADMIN_PASSWORD` privately and run `uv run python -m scripts.seed_admin` from the backend checkout.

On an isolated instance with `EVAL_ENABLED=true`, send the following to `POST /api/eval/actors`. Each count accepts 0–500. Rider capacity accepts 1–5.

```json
{"riders":1,"restaurants":1,"customers":1,"near":{"lat":28.61,"lng":77.2},"rider_capacity":2}
```

The response contains one array per role. Tokens last 24 hours. Riders start offline and must ping before dispatch.

```json
{
  "riders": [{"id":"<uuid>","token":"<jwt>","capacity":2}],
  "restaurants": [{"id":"<uuid>","token":"<jwt>"}],
  "customers": [{"id":"<uuid>","token":"<jwt>"}]
}
```

## Order checkout

All money is integer paise. Browse `GET /api/restaurants` and send a customer token to `POST /api/orders/quote`, then `POST /api/orders` with the same JSON and an `Idempotency-Key` header.

```json
{"restaurant_id":"<uuid>","items":[{"name":"Roll","quantity":2,"price":18000}],"drop":{"lat":28.61,"lng":77.2}}
```

Standard delivery costs ₹30 for the first 5 km. A 30-day Plus demo waives that amount. Each additional started kilometre costs ₹10. Use `POST /api/memberships/activate` with an idempotency key to activate Plus. Evaluation customers receive this term automatically.

Use a new key per checkout, with 1–128 printable ASCII characters and no spaces. Pass the quoted `total` as optional `expected_total` to reject a changed price. If the connection drops, resend the same request and key. For 48 hours a matching replay returns the original 201 receipt with `Idempotent-Replayed: true`. Changing the payload under the same key returns `422 IDEMPOTENCY_KEY_REUSED`. Read the latest state with `GET /api/orders/{order_id}`.

Check `GET /api/orders/{order_id}/cancellation-policy` before posting `{"status":"CANCELLED"}` to `/api/orders/{order_id}/status`. Customers can cancel while the order is `PLACED`. The owning restaurant or admin can cancel until pickup. A separate worker expires unpaid orders after 15 minutes outside evaluation.

A foreign order read returns 404. A status change by a nonparticipant returns 403. Illegal transitions return 409. Invalid input returns 422. The HTTP error body includes a request ID that matches the `X-Request-ID` response header.

```json
{"error":{"code":"PAYMENT_REQUIRED","message":"Waiting for payment","details":{},"request_id":"<uuid>"}}
```

## Mock payment

The mock provider sends this shape to `POST /api/payments/webhook`. Set `amount` to the order's exact `total` in paise, including any delivery fee.

```json
{"id":"evt_1","type":"payment.succeeded","data":{"order_id":"<uuid>","amount":36000}}
```

1. Serialize the JSON once. Join the Unix timestamp in seconds, a literal dot and the raw request bytes.
2. Compute the hexadecimal HMAC-SHA256 of those bytes using the backend's `WEBHOOK_SECRET`. Send the original body and one `X-Signature: t=<unix seconds>,v1=<hex>` header. [The simulator](scripts/simulate.py) implements this in `paid_order`.
3. Expect 200 with `{"received":true}`. An invalid signature or clock difference over 300 seconds returns 401. A repeated event returns `409 WEBHOOK_REPLAYED` by default. A mismatched amount returns 422.

An unpaid acceptance returns `409 PAYMENT_REQUIRED`. The mock worker refunds late and additional charges. Keep the signing key on the server.

## Rider presence

Send the rider bearer to `POST /api/riders/{id}/location` every five seconds with `{"lat":28.61,"lng":77.2}`. Optional `ts` is an integer Unix timestamp in seconds. Future timestamps are replaced by server receipt time. Older samples refresh presence without overwriting newer coordinates. Dispatch requires both a heartbeat and a usable GPS fix within 60 seconds. After acquiring the reservation locks, dispatch checks that the selected rider is still at the ranked location. If the rider moved, it rolls back and ranks again.

Send an authenticated `POST /api/riders/{id}/offline` with no body to end a shift. It removes the rider from search, releases pending reservations and wakes dispatch immediately. A worker also checks pending offers every second for silent riders and missed sign-offs. Accept checks freshness under lock, even before that worker runs. Existing assignments stay with the rider. Sign-off or 60 seconds of silence records a `RIDER_OFFLINE` event for active orders. A fresh ping restores availability.

## Dispatch and race checks

Run the API and worker together with Compose. On a single-process host, use `RUN_WORKER_IN_API=true docker compose up -d --build --wait api` with no separate worker running. Both modes dispatch from the queue outside HTTP requests. READY commits before enqueue. Redis GEO ranks riders within 5 km of pickup. The nearest eligible rider gets the offer. Equal distances favor lower load, then rider ID. An offer lasts 30 seconds. Expiry, decline or replacement releases the slot and starts a 60-second cooldown for that rider on this order. Lost messages are recovered from due READY orders. Each continuous rider shortage records one event and retries with capped backoff.

- Each pending offer reserves a slot. Under the order, offer and rider locks, acceptance rechecks presence and the deadline, then converts the reservation to an active delivery. PostgreSQL limits the sum of active and reserved slots to the rider's capacity.
- A retry of a successful accept returns 200. Late or replaced offers return 409. To pass an offer to the next rider, send `POST /api/riders/{id}/offers/{offerId}/decline` with no body.
- Admins can replace a pending offer at `POST /api/admin/orders/{id}/reassign` and audit counts at `GET /api/admin/invariants`.

Local `uv run pytest -q tests/integration/test_dispatch.py` exercised 40 dispatch attempts across five orders for a capacity-two rider, 50 parallel accepts of one offer, three expiry workers and a late accept. Two reservations, one assignment on replay, zero invariant violations.

`uv run pytest -q tests/integration/test_dispatch_races.py` also exercises a lost wakeup, interrupted reservation, expiry during a lock wait and two sets of 200 competing transitions. In the 300-READY stress test, 40 dispatchers reserved 200 distinct orders across 100 riders with two slots each. The remaining 100 orders stayed queued. The database audit reported zero violations.

### Verify rider handoff

Run `uv run pytest -q tests/integration/test_dispatch.py -k reoffer_before_timeout` to exercise sign-off, silence and a stale accept with two riders. The first rider loses the pending offer, the old accept returns 409 and the other rider receives the same order. The test checks the assignment audit.

In one local check through the combined gateway, the second rider's offer appeared 171 ms after starting the sign-off request. The second rider could retry acceptance with the same result. Timing includes polling and depends on worker load.

## Customer tracking contract

Open an order in the [web client](https://github.com/MayankKandpal03/tomato-frontend) or use either transport below as the owning customer or an admin.

### Server-sent events

Set `ACCESS_TOKEN` and `ORDER_ID` in your shell for an order you can view. Keep the connection open while a rider sends pings or a participant changes the order status.

```bash
curl -N -H "Authorization: Bearer $ACCESS_TOKEN" \
  -H "Accept: text/event-stream" \
  "http://127.0.0.1:8000/api/orders/$ORDER_ID/track"
```

| Event | Expected client behavior |
|---|---|
| `snapshot` | Initialize the order, position if available, and ETA. |
| `status` | Update the order state. |
| `location` | Update position, freshness and ETA. This event also carries ETA changes between pings. |
| `end` | Clear the position and close the stream after delivery or cancellation. |
| `error` | On expired credentials, authenticate again before reconnecting. |

A query token alone returns 401. In the browser, use streaming `fetch` to set the Authorization header. Each connection starts with a fresh snapshot and its own sequence numbers. Ignore keepalive comments sent roughly every 15 seconds. A five-second refresh can emit a changed ETA even while the rider is stationary.

### Socket.IO

Connect to `/socket.io` with the WebSocket transport and pass the bearer token value in the connection's `auth.token` field. Emit `order:subscribe` with `{"order_id":"<uuid>"}`. Wait for a successful acknowledgment before displaying updates. Listen for `order:snapshot`, `order:status` and `order:location`. Clear the marker on a terminal status. Emit `order:unsubscribe` with the same order ID when leaving. Riders can send `rider:location` and listen for `offer:new` and `offer:expired`. Fetch the current offer list after reconnecting.

### ETA and recovery

The estimate combines remaining preparation, pickup and handover time with the remaining route. The default model multiplies straight-line distance by 1.3 and assumes 22 km/h. `eta_seconds` is the remaining duration. `eta_at` is UTC. Both become null at delivery or cancellation.

The worker relays committed updates. Redis channels include the database number, so test pings and offers stay separate from application traffic. Viewers share batched assignment checks and refresh after a missed notification. Connected viewers receive missed status transitions in order. Recovered stages omit the old position and ETA. Location updates may be combined. Current estimates use the accepted pickup sequence and fresh position across order reads, support and tracking.

A position older than 30 seconds is `stale`. A rider silent for 60 seconds is `offline`. If the position store cannot be read, an active assignment reports `stale: true`, `offline: null` and `rider: null`. Support cannot infer rider silence from a failed read.

## Support

`POST /api/support/ask` takes `{"question":"Why is my order late?","order_id":"…"}`. Customers may omit the ID to select their latest active order. Admins must supply it. Try “Where is my order?” or “Why is it late?” Check `status`, `eta_seconds`, `delay_reason`, `grounded`, `tools_used` and `fallback` in the result. The [order tools](app/modules/support/tools.py) read the authorized order, timeline, rider ETA and delay evidence.

The worker classifies delays more than five minutes after the promised time and retains earlier batch drops as evidence. Current kitchen, dispatch and transit evidence takes priority over historical payment latency. The service handles order questions in English, Hindi and Hinglish. Admins see counts and examples at `GET /api/admin/delays`.

Without credentials the endpoint runs local order, ETA and delay tools and returns `fallback: true`. For optional [Cloudflare Workers AI](https://developers.cloudflare.com/workers-ai/models/gpt-oss-20b/), set `LLM_PROVIDER=cloudflare`, `CLOUDFLARE_ACCOUNT_ID` and `LLM_API_KEY` privately. The adapter sends a generic intent and locale, validates tool calls and caches selections. Order data is always refreshed. A shared daily guard limits requests. Provider errors use the local path. Concurrent misses for the same intent and language share one selection per process. The local database allows 160 uncached reservations per UTC day. Provider capacity may be lower. A timeout, quota refusal or invalid response falls back to local tools.

To verify live inference, use an account with [Workers AI access](https://developers.cloudflare.com/workers-ai/configuration/open-ai-compatibility/). Set the three private variables above in the shell or ignored `.env`. Leave `LLM_MODEL` empty for the configured model. After local setup run `uv run pytest -q -m live tests/live/test_provider.py -rs`. It uses two synthetic order questions, checks validated provider calls and current facts, and may consume quota. Missing configuration skips the test. Treat only a pass as live evidence. Normal tests and simulation require no provider calls. Check `support_provider_choices_total`, `support_provider_seconds`, `support_provider_tokens_total` and `support_answers_total` on an enabled API. Token totals depend on usage reported by the provider.

## Local simulator

Use the base Compose file on a disposable local instance. The driver reads `WEBHOOK_SECRET` from the environment or the backend's private `.env`. It needs an admin to check assignment counts. Set `ADMIN_EMAIL` and `ADMIN_PASSWORD` privately before seeding, or supply `ADMIN_TOKEN` and skip the seed command. Use different `--lat` values for back-to-back runs so previously online riders cannot receive new test offers.

```bash
EVAL_ENABLED=true DEMO_ENABLED=false docker compose up -d --build --wait
uv run python -m scripts.seed_admin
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

## Troubleshooting

| Symptom | What to check |
|---|---|
| `/health` works but `/ready` fails | Run `docker compose ps -a` and `docker compose logs --tail 80 migrate worker api`. Readiness checks the database migration revision, Redis and the dispatch heartbeat. It expires after 12 seconds without a successful poll. Idle polls with unacknowledged work cannot renew it. |
| Missing evaluation or demo routes | Check the running API's `/openapi.json`. Recreate the API and worker with the intended flags. The evaluation overlay always disables demo payment. |
| Payment returns 401 | Check the signing key, the server clock and the exact bytes sent. The evaluation overlay maps `EVAL_WEBHOOK_SECRET` to `WEBHOOK_SECRET` for the API and worker. The base stack uses `WEBHOOK_SECRET` directly. |
| A ready order has no offers | Check `/ready`, recent GPS and heartbeats, free capacity, distance from pickup and cooldown. Inspect `GET /api/admin/invariants` with an admin token. |
| The map stops updating | Check that the stream starts with `snapshot`, the token is valid and the proxy flushes events. Reconnect for a current snapshot. |

The API's [Prometheus endpoint](http://127.0.0.1:8000/metrics) includes offer outcomes, support selection, active streams, latency, queue depth and lag. Counters reflect events observed by each gateway. Use the admin audit for authoritative counts. The site gateway keeps metrics internal.
