# Tomato Live

[![CI](https://github.com/MayankKandpal03/tomato-live-dispatch/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/MayankKandpal03/tomato-live-dispatch/actions/workflows/ci.yml)

Tomato Live takes a delivery from a restaurant menu to a customer’s doorstep. Customers find nearby kitchens, reserve portions, pay through a signed mock webhook and track the rider. A customer-only code confirms handoff. PostgreSQL owns order state and rider capacity. Redis handles location search, dispatch jobs and live updates.

[Frontend repository](https://github.com/MayankKandpal03/tomato-frontend) · [Try a delivery](#interactive-delivery-demo) · [Live measurements](#live-measurements) · [Reading guide](#reading-guide) · [API contract](#api-contract) · [Deploy for grading](#deploy-for-grading) · [Production with Neon](#production-with-neon) · [Grading setup](#grading-setup) · [Load test results](#local-results)

**Railway grading deployment** · [API origin](https://tomato-live-dispatch-production-e770ebb0.up.railway.app) · [Swagger](https://tomato-live-dispatch-production-e770ebb0.up.railway.app/docs) · [Readiness](https://tomato-live-dispatch-production-e770ebb0.up.railway.app/ready)

Use synthetic data here. Membership, payments and refunds are simulated. The API and the dispatch worker share one service. A Redis Stream separates the HTTP request from rider matching.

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
DEMO_ENABLED=true docker compose up -d --build --wait
git clone https://github.com/MayankKandpal03/tomato-frontend.git "../Tomato Frontend"
cd "../Tomato Frontend"
npm ci
npm run dev
```

1. Visit the [client](http://localhost:5173/) and choose **Try a demo delivery**. The API creates a customer, a kitchen with five dishes and a rider. Each session has its own group. No shared password is needed.
2. As **Customer**, choose **New order**, add a Paneer roll, review the quote and place the order. Choose **Pay in demo**. This sends a signed event through the payment webhook.
3. Switch to **Restaurant**, accept the paid order and mark it ready. This queues the rider search. Switch to **Rider**, accept within 30 seconds and pick up the food.
4. Switch back to **Customer**. Check the map, remaining distance, ETA and support answers. When the simulated rider arrives, read the six-digit delivery OTP.
5. As **Rider**, enter the code and select **Mark delivered**. The customer can now review the rider and kitchen.

Reloading clears the session. To disable the local demo, run `DEMO_ENABLED=false docker compose up -d --wait`. The public site and grading configurations disable demo payments. Real GPS requires localhost or HTTPS.

For backend development without the API container, keep only the data services running after setup. Run `uv run alembic upgrade head` against the intended application database, then `DEMO_ENABLED=true RUN_WORKER_IN_API=true uv run uvicorn app.main:app --reload`. Avoid starting a second worker in this mode. The module exports `app` for platform discovery and retains `asgi` for existing launch commands. A request-only host needs a separate long-running `uv run python -m app.worker` process and a streaming gateway.

## Reading guide

Start with the [browser walkthrough](https://github.com/MayankKandpal03/tomato-frontend#try-an-order). Follow one order ID through [the browser test](https://github.com/MayankKandpal03/tomato-frontend/blob/main/tests/checkout.spec.ts) and `check_delivery` in [the API simulator](scripts/simulate.py). Both tell the same story from different callers.

```mermaid
flowchart LR
    UI[React client] -->|HTTP requests| API[FastAPI]
    API -->|Orders and payments| PG[(PostgreSQL)]
    PG -->|Due READY orders| W[Dispatch worker]
    W -->|Queue and retry| Q[Redis Stream]
    API -->|READY after commit| Q
    Q --> W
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
| `GEOCODER_URL`, `GEOCODER_COUNTRIES` | Optional Nominatim-compatible service, disabled by default. Country filter defaults to `in`. Leave the filter empty for all countries. |
| `EVAL_ENABLED`, `DEMO_ENABLED` | The app defaults both to false. Local Compose enables the demo by default. Evaluation exposes synthetic actors independently. |
| `CORS_ORIGINS` | Empty by default. Both Vite and the [site gateway](#combined-deployment) proxy API calls on the browser's origin. |
| `RATE_LIMIT_ENABLED`, `SURGE_ENABLED`, `BATCHING_ENABLED` | Rate limiting on, surge and batching off |

### Migration notes

Run `alembic upgrade head` once in the backend's pre-deploy step. [Alembic](migrations/env.py) takes a PostgreSQL advisory lock for the current schema before checking `alembic_version`. Overlapping deploys wait up to 30 seconds for a lock. Each migration statement has a 60-second limit. Both settings expire when the transaction ends. The API and worker retain their usual timeouts.

[Revision 0009](migrations/versions/0009_marketplace.py) adds menus, profiles, inventory, carrying weight and demo isolation. Back up persistent databases first. Finish or release any work above two slots per rider before migrating. Existing customers can save their address from **Edit address**. Existing kitchens need to add five distinct dishes to be discoverable. Pre-migration riders receive a 15 kg limit.

This version needs no new migration. Use this repository's revision 0009. Another checkout with a different 0009 schema cannot share this database safely. Check for `orders.sandbox_id`, `riders.load_g`, `dishes.sold` and `dishes.held` before switching an existing database. A revision number alone cannot distinguish two different migrations.

The readiness probe checks the migration head and resolves profile, stock and dispatch columns without fetching customer rows. If `/ready` or signup returns 503 after a database switch, inspect the migration job and verify the database target. For a behind database from this repository, run its migration job before restarting API and worker. If the database already says 0009 but has the other schema, back it up and use an isolated database or a reviewed conversion. Do not stamp over the mismatch.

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

## Deploy for grading

Use this path for a **disposable evaluation host**. One always-on Docker host runs PostgreSQL, Redis, migrations, the API, a separate dispatch worker and the browser behind Caddy. The grading key can authorize mock payments and the actor endpoint creates accounts. Use separate data and credentials for real users. For managed services, see [Production with Neon](#production-with-neon).

### 1. Prepare a clean host

Point a DNS name at the host. Allow inbound TCP 80 and 443. Install Git, Bash, OpenSSL, Python 3, uv and Docker with Compose 2.24.4 or newer. Run the next commands in one Bash shell. A dedicated Compose project name keeps the grading volumes separate from local development.

```bash
git clone https://github.com/MayankKandpal03/tomato-live-dispatch.git Tomato
git clone https://github.com/MayankKandpal03/tomato-frontend.git "Tomato Frontend"
cd Tomato
```

### 2. Set the host environment

Keep real secrets in your host’s secret settings or a private file outside Git. The browser uses the same origin and needs no API keys. Commit only the [example configuration](.env.example). GitHub Actions supplies its own temporary test values.

| Variable | What to set on this host |
|---|---|
| `SITE_ADDRESS` | Public DNS hostname without a scheme or path, such as `dispatch.example.org`. |
| `POSTGRES_PASSWORD` | Fresh random hex for the local PostgreSQL container. Keep this value when reusing its volume. |
| `JWT_SECRET` | Independent random value of at least 32 bytes. Use the same key across API instances. |
| `WEBHOOK_SECRET` | Independent random key for the base configuration. |
| `EVAL_WEBHOOK_SECRET` | The organizer’s exact key from the brief. The evaluation overlay injects this as `WEBHOOK_SECRET` into the API and worker. The release checker needs it exported too. |
| `BATCHING_ENABLED`, `SURGE_ENABLED` | Set both to `true` for the bonus checks. Rate limiting is enabled by the evaluation overlay. |
| `EVAL_ENABLED`, `DEMO_ENABLED`, `RUN_WORKER_IN_API` | The combined files select `true`, `false` and `false` respectively. Leave the worker as its own service. |
| `DATABASE_URL`, `REDIS_URL` | The base stack constructs these internally. Only supply your own URLs in the [managed stack](#production-with-neon). |
| `LLM_PROVIDER`, `LLM_MODEL`, `LLM_API_KEY` | Optional. See [support](#support). Cloudflare also needs `CLOUDFLARE_ACCOUNT_ID`. Local tools work without a provider. |
| `GEOCODER_URL`, `GEOCODER_COUNTRIES` | Optional backend address lookup. Explicit map pins work with a blank URL. |

For a fresh grading checkout, the following creates the private file only if it does not exist. Replace the sample hostname. Keep the grading key in the current shell or a host secret manager.

```bash
export SITE_ADDRESS=dispatch.example.org
if [[ ! -e .env ]]; then
  (umask 077
   set -C
   cat > .env <<EOF
SITE_ADDRESS=$SITE_ADDRESS
POSTGRES_PASSWORD=$(openssl rand -hex 32)
JWT_SECRET=$(openssl rand -hex 32)
WEBHOOK_SECRET=$(openssl rand -hex 32)
BATCHING_ENABLED=true
SURGE_ENABLED=true
RUN_WORKER_IN_API=false
EOF
  )
fi
read -rsp "Grading webhook key: " EVAL_WEBHOOK_SECRET
echo
export EVAL_WEBHOOK_SECRET
```

### 3. Start and verify

```bash
stack=(docker compose -p tomato-grading -f docker-compose.yml -f docker-compose.site.yml -f docker-compose.eval.yml)
"${stack[@]}" config --quiet &&
"${stack[@]}" up -d --build --wait &&
"${stack[@]}" ps -a
bash scripts/check_release.sh "https://$SITE_ADDRESS" --probes-only
bash scripts/check_release.sh "https://$SITE_ADDRESS" --check-bonuses
```

Expect `migrate` to exit with code 0. Check `/health`, `/ready`, `/openapi.json` and `/docs` for HTTP 200. The second release check creates test data and exercises signed payment, dispatch, SSE, support, delivery, batching, surge and rate limiting. On a failure, inspect `"${stack[@]}" logs --tail 80 migrate api worker web` and the [troubleshooting table](#troubleshooting). Before handing over the origin, confirm that `/api/eval/actors` appears in Swagger and `/api/demo/session` is absent. Use the same Compose files, host variables and project name for subsequent updates.

## Production with Neon

Use [the production template](.env.production.example) and [standalone Compose file](docker-compose.production.yml) on an always-on Docker host. Clone both repositories side by side, point your DNS name at that host and allow inbound TCP 80 and 443. The API, worker and migration use your managed services. Only Caddy publishes ports. No private credentials belong in the frontend.

1. For a fresh checkout, run `(umask 077 && cp -n .env.production.example .env.production)`. Keep an existing private file. Fill in `SITE_ADDRESS` with the hostname and adjust `FRONTEND_PATH` if necessary.
2. Copy the **direct** Neon connection details, with pooling switched off. Use `postgresql+asyncpg://ROLE:PASSWORD@HOST:5432/neondb?ssl=verify-full`. Replace the database name if needed. URL-encode credentials. This driver takes `ssl` as the connection keyword. Remove the console's `sslmode` and `channel_binding` query options. See [Neon connections](https://neon.com/docs/connect/connect-from-any-app) and [TLS verification](https://neon.com/docs/connect/connect-securely).
3. Set `REDIS_URL` to the service’s TLS TCP endpoint, including its port and database 0. [Aiven for Valkey Free](https://aiven.io/docs/products/valkey/concepts/valkey-free-tier) is a Redis-compatible option with 1 GB RAM and a 50% memory limit. Keep [TLS](https://aiven.io/docs/products/valkey/howto/manage-ssl-connectivity) enabled and change its `valkeys://` scheme to `rediss://` for this client. Verify the provider with the release check on an isolated instance. Local tests use Redis 7.4.
4. Supply separate private values for `JWT_SECRET` and `WEBHOOK_SECRET`. Run `openssl rand -hex 32` once for each missing key. Configure the same webhook secret on the mock provider. Leave `LLM_API_KEY` blank for local tools or configure [support](#support). Run `chmod 600 .env.production`.
5. Validate and start from the backend repository. The first command validates the Compose configuration without printing secrets. The second applies migrations and starts the services. Replace the sample hostname for the final check.

```bash
docker compose --env-file .env.production -f docker-compose.production.yml config --quiet
docker compose --env-file .env.production -f docker-compose.production.yml up -d --build --wait
docker compose --env-file .env.production -f docker-compose.production.yml ps -a
bash scripts/check_release.sh https://tomato.example.org --probes-only
```

**Free-tier limits matter for this worker.** [Neon Free](https://neon.com/docs/introduction/plans) lists 100 CU-hours per project per month. Frequent SQL scans can prevent scale-to-zero. At a sustained 0.25 CU, 30 days would use 180 CU-hours. For a free demo, run only during testing and monitor usage. [Upstash Free](https://upstash.com/pricing/redis) lists 500,000 commands monthly. Even one command per second would exceed that. The worker also needs GEO, consumer groups, blocking reads, Lua and Pub/Sub. For predictable local use, [the combined stack](#combined-deployment) runs Redis and PostgreSQL on the same host.

For a private admin account, set `ADMIN_EMAIL` and `ADMIN_PASSWORD` in the shell only for the seed step. From the same backend checkout run `docker compose --env-file .env.production -f docker-compose.production.yml run --rm --no-deps -e ADMIN_EMAIL -e ADMIN_PASSWORD api python -m scripts.seed_admin`. Clear those variables after use.

The production stack pins both synthetic actor creation and mock payment buttons off. For a separate grading deployment with external stores, use its own checkout, domain, isolated database, Redis instance and private file. Export `EVAL_WEBHOOK_SECRET` from the brief, append `-f docker-compose.eval.yml` after the production file and run the [grading checks](#grading-setup).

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
| Inspect an offer | `GET /api/riders/{id}/offers/details` | Rider sees pickup, drop, distance, weight and offer expiry. The grader list keeps exactly two fields. |
| Read assigned stops | `GET /api/riders/{id}/route` | Own rider token. Returns the next pickups and drops with cumulative distance and ETA. |
| Get the handoff code | `GET /api/orders/{order_id}/otp` | Owning customer only. Returns `otp` and `expires_in` with private, non-cacheable response headers. |
| Read an order | `GET /api/orders/{order_id}` | Customer, restaurant, assigned rider or admin. Returns the current order and ETA. |
| Follow delivery | `GET /api/orders/{id}/track` | Owning customer or admin. Streams [server-sent events](#server-sent-events). |
| Ask about an order | `POST /api/support/ask` | Owning customer or admin. Returns an answer and the tools used. |

**Order stages** follow `PLACED → ACCEPTED → READY → PICKED_UP → DELIVERED`. Payment allows the restaurant to accept. Marking food ready queues dispatch. Accepting an offer assigns the rider while the order stays `READY`. The assigned rider picks up and completes the handoff. Registered and demo orders require a customer code. See [evaluation delivery](#order-checkout) for the isolated test flow.

## Identity

Use `POST /api/auth/register` with `email`, an 8–256 character `password`, `name`, `phone` (7–15 digits with an optional leading +) and `role`. Log in at `POST /api/auth/login` and send the returned bearer token to `GET /api/auth/me`.

A 422 registration error includes the request ID, a safe hint and `error.details.fields` for recognized invalid fields. For example, a malformed email returns `["email"]`. The API never includes submitted values in these hints. Spaces, parentheses and dashes in phone numbers are removed. Include at least one non-space password character. Missing customer pins use `home_lat` and `home_lng`, while kitchens use `lat` and `lng`. To try the full flow, use the registration example in [Swagger](http://127.0.0.1:8000/docs), choose a new email, log in with the same credentials, paste the token in **Authorize** and read `GET /api/auth/me`. Check the returned ID and role against the registration receipt.

| Role | Additional registration fields |
|---|---|
| `customer` | `age`, full `address`, `home_lat`, `home_lng` |
| `restaurant` | Use the kitchen name as `name`. Supply `owner_name`, `address`, `lat`, `lng`, `description`, `cuisine`, `opens_at` and `closes_at` in HH:MM. Preparation defaults to 15 minutes. |
| `rider` | `age`, `vehicle`, `max_load_g` and optional `capacity` of 1 or 2 orders, default 2 |

The client offers an explicit address search using Photon, device GPS or a manual pin. Confirm the destination before submitting. A customer can change it with `POST /api/auth/address` and `{"address":"14 Market Road, New Delhi","lat":28.61,"lng":77.2}`. Existing orders retain their destination.

`GET /api/auth/me` returns your own profile. Use `PATCH /api/auth/me` with just the fields that changed. Customers can update their address and pin. Restaurants can update kitchen details and hours. Riders can change their vehicle, slot count and load limit. A reduction below current reservations plus active deliveries returns 409. Role, account identity and live counters cannot be edited. The API accepts formatted phone numbers, and riders may use `max_load_kg` in place of `max_load_g` and supply `vehicle_type` plus `vehicle_number` in place of `vehicle`.

The backend also accepts an address object containing `line1`, `area`, optional `landmark`, `city`, `state` and a six-digit string `pincode`. It stores a printable address. A profile edit uses `lat` and `lng` for either address type.

**Optional address lookup.** Configure a trusted `GEOCODER_URL` to enable `GET /api/auth/geocode?q=Janpath` or `GET /api/auth/geocode?lat=28.61&lng=77.2`. Results contain `label`, `lat` and `lng`. When both coordinates are omitted on registration or an address edit through PATCH, the configured provider receives the address and the first match supplies the pin. Explicit coordinates skip that lookup. With no provider, submit a confirmed pin. Search results are cached in Redis for 24 hours. Avoid logging query strings at the proxy.

Admins cannot register through the public API. After migrations, set `ADMIN_EMAIL` and `ADMIN_PASSWORD` privately and run `uv run python -m scripts.seed_admin` from the backend checkout.

On an isolated instance with `EVAL_ENABLED=true`, send the following to `POST /api/eval/actors`. Each count accepts 0–500. Rider capacity accepts 1–2.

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

## Menus and inventory

The restaurant adds a dish at `POST /api/restaurants/menu` and replaces it at `POST /api/restaurants/menu/{dish_id}`. Use integer paise for all money.

Use `PATCH /api/restaurants/menu/{dish_id}` to change just the price or pause a dish with `{"available":false}`. `DELETE` on the same URL removes a dish only when it has no holds or sales today. Removing the fifth dish hides the kitchen from new customers. The discovery list includes the customer's `delivery_fee` in paise.

```json
{"name":"Paneer roll","description":"Paneer with mint chutney","daily_quantity":20,"portion_size":250,"unit":"g","price":18000,"available":true}
```

Five distinct names make the kitchen visible. Matching ignores case and extra spaces. Hours are recorded, and kitchens can currently accept orders around the clock. Customers call `GET /api/restaurants` for live kitchens within 18 km of their saved pin, nearest first. `GET /api/restaurants/{restaurant_id}/menu` shows each dish's `remaining` portions and `orderable` flag. The owner can view and edit a menu before launch.

The kitchen sets a daily portion limit. The service subtracts confirmed sales and current holds. At midnight in India, yesterday's sales stop counting and existing holds stay reserved. Pausing a dish or reaching zero blocks new purchases. Editing the limit cannot undo confirmed portions or active holds. Units are `g`, `kg`, `ml`, `l` and `pieces`. Load estimates count 1 ml as 1 g and require `grams_per_piece` for pieces.

## Order checkout

Send a customer token to `POST /api/orders/quote`, then submit the same basket to `POST /api/orders` with an `Idempotency-Key` header. A menu item can be just `{"dish_id":"<uuid>","quantity":2}`. The server reads its name, price and weight. Sending the displayed name and price as well protects the customer against a stale menu.

```json
{"restaurant_id":"<uuid>","items":[{"dish_id":"<uuid>","name":"Paneer roll","quantity":2,"price":18000}],"note":"Chutney on the side"}
```

The saved home determines delivery. Optional `drop` and `address` must match it. Both endpoints validate restaurant, distance, menu and quantity. Only creation locks dishes in ID order and reserves portions. Payment converts the hold to a sale. A signed `payment.failed`, unpaid cancellation or 15-minute expiry releases it. Paid cancellations trigger a full mock refund and keep the sale counted.

**Current pricing defaults** use straight-line distance, rounded up to metres, for the 18 km cap and fees. Standard delivery is ₹30 through 5 km. Plus waives ₹30. Both plans charge ₹10 for each started kilometre above 5 km. A 5,001 m delivery costs ₹40 standard or ₹10 with Plus. `POST /api/memberships/activate` accepts an idempotency key for a ₹99 mock purchase valid for 30 days.

**Evaluation compatibility.** Actors from `/api/eval/actors` start with Plus and can supply their own `drop` and catalog-free items with name, price and quantity. All orders require a valid signed payment before restaurant acceptance and become eligible for dispatch at `READY`. With evaluation enabled, only the assigned rider on an evaluation order can complete delivery with `{"status":"DELIVERED"}` alone. An explicitly supplied OTP is still checked. The tests exercise the same state, ownership, route, capacity and payment rules.

Use a new key per checkout, with 1–128 printable ASCII characters and no spaces. Pass the quoted `total` as optional `expected_total` to reject a changed price. If the connection drops, resend the same request and key. Identical in-flight requests from one customer share a single checkout in each API process. PostgreSQL enforces the key across processes. For 48 hours a matching replay returns the original 201 receipt with `Idempotent-Replayed: true`. Changing the payload under the same key returns `422 IDEMPOTENCY_KEY_REUSED`. Read the latest state with `GET /api/orders/{order_id}`.

Check `GET /api/orders/{order_id}/cancellation-policy` before posting `{"status":"CANCELLED"}` to `/api/orders/{order_id}/status`. Customers can cancel while the order is `PLACED`. The owning restaurant or admin can cancel until pickup. A separate worker expires unpaid orders after 15 minutes.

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

Unpaid menu orders are hidden from the restaurant. Attempting to accept a visible unpaid order returns `409 PAYMENT_REQUIRED`. The mock worker refunds late and additional charges. Keep the signing key on the server.

## Rider presence

Send the rider bearer to `POST /api/riders/{id}/location` every five seconds with `{"lat":28.61,"lng":77.2}`. Optional `ts` is a Unix timestamp in seconds, fractional seconds or milliseconds (for example, `Date.now()`). Future timestamps are replaced by server receipt time. Older samples refresh presence without overwriting newer coordinates. Dispatch requires both a heartbeat and a usable GPS fix within 60 seconds. After acquiring the reservation locks, dispatch checks that the selected rider is still at the ranked location. If the rider moved, it rolls back and ranks again.

Send an authenticated `POST /api/riders/{id}/offline` with no body to end a shift. It removes the rider from search, releases pending reservations and wakes dispatch immediately. A worker also checks pending offers every second for silent riders and missed sign-offs. Accept checks freshness under lock, even before that worker runs. Existing assignments stay with the rider. Sign-off or 60 seconds of silence records a `RIDER_OFFLINE` event for active orders. A fresh ping restores availability.

## Dispatch and race checks

Run the API and worker together with Compose. On a single-process host, use `RUN_WORKER_IN_API=true docker compose up -d --build --wait api` with no separate worker running. Both modes dispatch from the queue outside HTTP requests. The READY transaction records a due time in PostgreSQL. After commit the API writes a message to a Redis Stream. The worker republishes due jobs if that message is lost. Matching and reservation run only in the consumer. Redis GEO ranks riders within 5 km of pickup. The nearest eligible rider gets the offer. Equal distances favor lower load, then rider ID. An offer lasts 30 seconds. Expiry, decline or replacement releases the slot and starts a 60-second cooldown for that rider on this order. Recovery waits five seconds before replaying a missing READY message. It gives first attempts priority over retries and pauses when the stream has 50 unread entries. The consumer reads the orders for a batch in one query and rechecks each order under lock before reserving capacity.

During a continuous rider shortage, the worker records one shortage event. Scheduled retries start at two seconds and double up to five minutes. At that cap, 26 abandoned orders schedule about five retries per minute, down from 104 at the old 15-second cap. These estimates exclude rider availability signals.

A first ping after going offline or a committed release of a slot adds the rider ID to `riders:freed`. Every half second the worker checks a batch of these hints and brings up to five nearby retries per free rider forward, oldest first. A missed hint leaves the normal retry timer intact. The worker still ranks the full set of nearby candidates before reserving.

`GET /api/riders/{id}/route` returns an empty list without a fresh position or assigned work. Each stop has `order_id`, `kind`, `point`, `address`, `distance_m` and `eta_seconds`. For two independent deliveries the planner checks at most 24 sequences and excludes drops before their pickups. The shortest suggested path can change after a ping. An accepted batch keeps its promised sequence. Customer tracking shows only the customer's own stop and includes any earlier stop in the remaining distance and ETA.

- Each pending offer reserves a slot and the complete food load in grams. The conditional update checks both the two-order ceiling and the rider’s remaining weight allowance. Under the order, offer and rider locks, acceptance rechecks presence and the deadline, then converts the reservation to an active delivery. PostgreSQL limits the sum of active and reserved slots to the rider's capacity.
- A retry of a successful accept returns 200. Late or replaced offers return 409. To pass an offer to the next rider, send `POST /api/riders/{id}/offers/{offerId}/decline` with no body.
- Admins can replace a pending offer at `POST /api/admin/orders/{id}/reassign` and audit counts at `GET /api/admin/invariants`.

Local `uv run pytest -q tests/integration/test_dispatch.py` exercised 40 dispatch attempts across five orders for a capacity-two rider, 50 parallel accepts of one offer, three expiry workers and a late accept. Two reservations, one assignment on replay, zero invariant violations.

`uv run pytest -q tests/integration/test_dispatch_races.py` also exercises a lost wakeup, interrupted reservation, expiry during a lock wait and two sets of 200 competing transitions. In the 300-READY stress test, 40 dispatchers reserved 200 distinct orders across 100 riders with two slots each. The remaining 100 orders stayed queued. The database audit reported zero violations.

### Verify rider handoff

Run `uv run pytest -q tests/integration/test_dispatch.py -k reoffer_before_timeout` to exercise sign-off, silence and a stale accept with two riders. The first rider loses the pending offer, the old accept returns 409 and the other rider receives the same order. The test checks the assignment audit.

In one local check through the combined gateway, the second rider's offer appeared 171 ms after starting the sign-off request. The second rider could retry acceptance with the same result. Timing includes polling and depends on worker load.

## Delivery verification

After pickup, the worker checks every two seconds for a rider fix less than 30 seconds old within 1 km of the destination. A customer read also checks for arrival. Only the owning customer can read `GET /api/orders/{id}/otp`. A waiting response contains `{"otp":null,"expires_in":0}`. The six-digit code lasts ten minutes. After expiry, a fresh nearby position allows a replacement. Order reads and live frames include `otp_ready` when a recent fix allows code issuance. The code itself is private.

At handoff, the assigned rider sends `{"status":"DELIVERED","otp":"123456"}` to the status endpoint with the customer's actual code, preserving leading zeroes. Five attempts are allowed per ten-minute attempt window. The order lock and terminal state prevent reuse. Delivery records `delivered_at`, releases grams and the active slot, ends tracking and opens reviews. OTPs stay out of order history, support answers and live streams.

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

The estimate combines remaining preparation, pickup and handover time with the remaining route. The default model multiplies straight-line distance by 1.3 and assumes 22 km/h. `remaining_m` reports remaining route distance when a position is available. `pickups_before_you` counts planned pickups before your delivery, including your own if still pending. `stops_before_you` counts earlier deliveries. A rider taking a second job can change these counts and the ETA without changing your order status. The simulator checks ETA as the route shortens with the same order version and stop counts. `eta_seconds` is the remaining duration. `eta_at` is UTC. Both become null at delivery or cancellation.

The worker relays committed updates. Redis channels include the database number, so test pings and offers stay separate from application traffic. Viewers share batched assignment checks and refresh after a missed notification. Connected viewers receive missed status transitions in order. Recovered stages omit the old position and ETA. Location updates may be combined. Current estimates use the accepted pickup sequence and fresh position across order reads, support and tracking.

A position older than 30 seconds is `stale`. A rider silent for 60 seconds is `offline`. If the position store cannot be read, an active assignment reports `stale: true`, `offline: null` and `rider: null`. Support cannot infer rider silence from a failed read.

## Support

`POST /api/support/ask` takes `{"question":"Why is my order late?","order_id":"…"}`. Customers may omit the ID to select their latest active order, or their most recent completed or cancelled order when none are active. “Why so late?” and “How long will it take?” use the same grounded lookups. Admins must supply it. Try “Where is my order?” or “Why is it late?” Check `status`, `eta_seconds`, `delay_reason`, `grounded`, `tools_used` and `fallback` in the result. The [order tools](app/modules/support/tools.py) read the authorized order, timeline, rider ETA and delay evidence.

The worker classifies delays more than five minutes after the promised time and retains earlier batch drops as evidence. Current kitchen, dispatch and transit evidence takes priority over historical payment latency. The service handles order questions in English, Hindi and Hinglish. Admins see counts and examples at `GET /api/admin/delays`.

Support always reads authorized order data. A provider only selects tools from a fixed list using a generic intent and language. Raw questions, OTPs and order records stay local. Missing credentials, a timeout, rate limiting, invalid tool arguments or model prose trigger local tool selection with `fallback: true`. Cached selections still fetch fresh facts.

| Provider | Backend settings | Free-tier considerations |
|---|---|---|
| Local tools | Leave `LLM_API_KEY` empty | No external request. Good for local development and tests. |
| [Groq](https://console.groq.com/docs/tool-use/overview) | `LLM_PROVIDER=groq`, `LLM_MODEL=openai/gpt-oss-20b` or `openai/gpt-oss-120b`, `LLM_API_KEY` | Start with 20B. Both have free-plan [request and token limits](https://console.groq.com/docs/rate-limits). |
| [Cloudflare Workers AI](https://developers.cloudflare.com/workers-ai/models/gpt-oss-20b/) | `LLM_PROVIDER=cloudflare`, `LLM_MODEL=@cf/openai/gpt-oss-20b`, `CLOUDFLARE_ACCOUNT_ID`, `LLM_API_KEY` | Check the account's [daily allocation](https://developers.cloudflare.com/workers-ai/platform/pricing/). |

Tomato caps uncached provider attempts at 160 per UTC day. Provider limits may be lower. To verify an uncached call, configure provider values in your shell or ignored local `.env` after local setup and run `uv run pytest -q -m live tests/live/test_provider.py -rs`. This uses synthetic order questions and may consume provider quota. Only a pass verifies live inference. Monitor `support_provider_choices_total`, `support_provider_seconds`, `support_provider_tokens_total` and `support_answers_total`.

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

### CI dispatch measurements

The [full dispatch run on commit ef72bb6](https://github.com/MayankKandpal03/tomato-live-dispatch/actions/runs/52123633361/job/161173991802) delivered **300 of 300 orders with zero assignment or capacity violations**. The [release test](tests/integration/test_release.py) used one API process with the embedded queue worker, ten database connections and five concurrent dispatches. The API, PostgreSQL and Redis ran on the same GitHub Actions machine. These timings exclude external network latency. Railway results are [listed separately](#live-measurements).

The simulator sent 300 orders over 119.614 seconds to 100 moving riders with two slots each. It used seed 7, normal rider responses and rate limiting. Batching and surge were disabled during this workload and passed separate delivery checks. First-offer latency measures READY to the first persisted offer, excluding rider polling.

| Time from first order | Created | Offered | Assigned | Delivered |
|---|---:|---:|---:|---:|
| 120 seconds | 300 | 299 | 260 | 259 |
| 186.898 seconds | 300 | 300 | 300 | 300 |

The simulator deliberately ignored 38 offers and attempted to accept 19 after the deadline. All 57 expired and all 19 late attempts were rejected. All 20 sampled tracking streams ended. The same run also tested three small groups with prompt acceptance in separate pickup areas.

| Orders / riders | First offer p50 | First offer p95 | Expired offers | Violations |
|---|---:|---:|---:|---:|
| 1 / 1 | 27 ms | 27 ms | 0 | 0 |
| 6 / 6 | 13 ms | 27 ms | 0 | 0 |
| 20 / 15 | 16 ms | 39 ms | 0 | 0 |
| 300 / 100 | 19 ms | 41 ms | 57 | 0 |

The test flags a first-offer p95 of 12 seconds or more, using the earlier single-order delay as a regression threshold. It exercises evaluation cleanup only on its own disposable volumes.

### Local results

**Historical baseline.** These measurements predate the status-only evaluation path and faster retries. They describe earlier local runs. Both local runs used 100 moving riders with capacity two, signed payments, OTP delivery, batching, surge and rate limiting. Counts in the first four numeric columns use the first 120 seconds. Both runs completed 20 tracking streams and reported **zero assignment violations**.

| Run | Created | Offered | Assigned | Delivered | Final delivered | Last delivery | First offer p50 / p95 |
|---|---:|---:|---:|---:|---:|---:|---:|
| 300 orders, prompt acceptance, separate worker | 300 | 300 | 300 | 300 | 300 | 90.393 s | 226 / 422 ms |
| 200 orders, normal acceptance, embedded worker | 200 | 199 | 174 | 172 | 200 | 165.603 s | 727 / 2,585 ms |

The clean 300-order run used `--duration 85 --fast --seed 7` with a dedicated worker. Arrivals spanned 84.947 seconds. It replayed 15 creates, rejected six forged payments and rejected 15 webhook replays. The 200-order run used 120 seconds of arrivals and exercised 34 expired offers. All 14 intentionally late accept attempts were rejected.

These are local runs on different worker configurations. An earlier 300-order run on a reused stack timed out as recovery duplicated unread work. After adding queue backpressure, that backlog drained. A later HTTP polling connection failed while retesting on the reused stack. Use a fresh isolated stack for reproducible timings.

### Live measurements

These are the reported Railway results **before the dispatch changes**. The 300-order, 100-rider, two-minute simulation still needs a fresh live run. The database race test above measures reservation safety separately.

| Check | Observed on Railway |
|---|---|
| HTTP latency | About 90 ms for `/health`, 1,080 ms for a single-query endpoint and 3.8 s for checkout |
| READY to first observed offer | 12 s for one order on a clean queue, about 40 s on average for six simultaneous orders |
| 20 orders and 15 riders | No offers observed within 50 s |
| Parallel checkout | 20 requests with the same key created one order. Some requests returned 409 or 503 |
| Order and payment rules | All six illegal transitions and forged, modified, stale, replayed and wrong-amount payments were rejected |
| Tracking | ETA fell from 594 s to 30 s as the rider approached |
| Support | Grounded fallback replies took 3–8 s. The run did not establish live inference |
| Bonuses | Rate limiting worked. Batching and surge still need a live check |

#### Recheck the Railway deployment

1. Check the API, Postgres and Redis [regions](https://docs.railway.com/deployments/regions) and use their [private addresses](https://docs.railway.com/networking/private-networking). In the deployed API shell, run `python -m scripts.evaluation`. It reports the API region, the median of five warm `SELECT 1` and Redis `PING` calls, and a preview of evaluation records. HTTP latency alone cannot identify the slow service.
2. If the grading environment is disposable, back it up and stop test traffic. Check the preview, then run `python -m scripts.evaluation --reset` **once** in the same shell. It removes all marked evaluation actors, their orders and related dispatch data. It leaves registered accounts and demo sessions alone. Rerun the preview to confirm zero counts. This command requires `EVAL_ENABLED=true`. Keep it out of startup and pre-deploy commands.
3. Use `RUN_WORKER_IN_API=true` for a single service. Keep `RATE_LIMIT_ENABLED=true`. Start with `BATCHING_ENABLED=false` and `SURGE_ENABLED=false`. For [live support](#support), configure `LLM_PROVIDER=groq`, `LLM_MODEL=openai/gpt-oss-20b` and a private `LLM_API_KEY` in the API service. Keep secrets out of Git.
4. From a local checkout, set `PUBLIC_URL` to the origin above and supply `EVAL_WEBHOOK_SECRET` privately. Run `bash scripts/check_release.sh "$PUBLIC_URL" --probes-only`, then `bash scripts/check_release.sh "$PUBLIC_URL" --require-live-ai` for one delivery. Check a small order burst and confirm timely offers before increasing load.
5. Once dispatch is fast, enable `BATCHING_ENABLED=true` and `SURGE_ENABLED=true`, redeploy, and rerun the delivery check with `--check-bonuses --require-live-ai`. Verify capacity and offer times again before the full simulation. Record the commit, region, worker count, time to first offer, completions within 120 seconds and any assignment violations.

## Optional matching and reviews

- `RATE_LIMIT_ENABLED=true` uses Redis buckets and returns 429 with retry information. Per minute the limits are 600 creates per customer, 120 location updates per rider, 10 support calls per user, 10 logins per IP and email, 60 registrations per IP and 30 address lookups per IP. Payment callbacks are exempt.
- `SURGE_ENABLED=true` counts waiting pickups and free slots within the same geographic radius. At a ratio of 1.5 it widens the search to 8 km and groups up to `WORKER_CONCURRENCY` jobs for at most `SURGE_WINDOW_SECONDS` (default 1, maximum 2). Each match keeps its zone for that window. Older two-second waiting bands take priority. Matching shares capacity across zones and ranks pairs by distance, load and ID. View recent zones at `GET /api/admin/surge`. Prices and the acceptance deadline stay fixed.
- `BATCHING_ENABLED=true` can pair a second order before pickup. Pickups must be within 300 m, drops within 1.5 km, projected detour at most six minutes and the proposed rider must be the closest eligible rider. Acceptance rechecks the current distance against the radius recorded when the offer was made. Collect both orders in pickup order before delivering the first drop. Early stops return `409 ROUTE_OUT_OF_ORDER`. The stream reports `batched` and `stops_before_you`.
- After delivery the customer may `POST /api/orders/{id}/reviews` once per party with `{"kind":"rider","stars":5,"comment":"On time"}` or kind `restaurant`. GET the same path for permitted feedback. Aggregate scores are available at `/api/restaurants/{id}/rating` and `/api/riders/{id}/rating`.

The controlled checks completed a shared two-order route, rejected the second pickup before the first and returned 429 on the eleventh support request. With two waiting pickups, the worker offered a job to a rider 6.117 km away. The rider accepted and delivered it. Run `uv run pytest -q tests/integration/test_bonuses.py` for the corresponding rule and queue checks.

## Troubleshooting

| Symptom | What to check |
|---|---|
| Lock timeout creating `alembic_version` | Check for another migration on the same database. Let it finish, then retry one deploy. If it recurs, inspect `pg_blocking_pids(pid)` in `pg_stat_activity` during the wait. Keep the database and migration history intact. |
| API domain shows a host's 404 page | Open `/health` and `/docs`. The API alone returns JSON 404 at `/`. If the host's page also appears at `/health`, check the active deployment, domain, environment and target port `8000`. |
| `/health` works but `/ready` fails | Run `docker compose ps -a` and `docker compose logs --tail 80 migrate worker api`. Readiness checks the database migration revision, Redis and the dispatch heartbeat. It expires after 12 seconds without a successful poll. Idle polls with unacknowledged work cannot renew it. |
| Missing evaluation or demo routes | Check the running API's `/openapi.json`. Recreate the API and worker with the intended flags. The evaluation overlay always disables demo payment. |
| Registration returns 422 | Correct the fields in `error.details.fields`. Include a confirmed pin unless backend geocoding is enabled. A 409 on a repeated email means the account already exists. |
| Authentication returns 401 | Log in with the registered email and password. Send `Authorization: Bearer <token>`. Check token expiry and consistent API signing keys. |
| Registration or login returns 503 | Check `/ready` and the [migration notes](#migration-notes). The database and its actual columns must match this checkout. |
| Payment returns 401 | Check the signing key, the server clock and the exact bytes sent. The evaluation overlay maps `EVAL_WEBHOOK_SECRET` to `WEBHOOK_SECRET` for the API and worker. The base stack uses `WEBHOOK_SECRET` directly. |
| A paid order has no offers | Check `/ready`, recent GPS and heartbeats, slot and weight limits, distance from pickup and cooldown. Confirm that the restaurant marked the paid order READY. Inspect `GET /api/admin/invariants` with an admin token. |
| The map stops updating | Check that the stream starts with `snapshot`, the token is valid and the proxy flushes events. Reconnect for a current snapshot. |

The API's [Prometheus endpoint](http://127.0.0.1:8000/metrics) includes offer outcomes, support selection, active streams, latency, queue depth and lag. Counters reflect events observed by each gateway. Use the admin audit for authoritative counts. The site gateway keeps metrics internal.
