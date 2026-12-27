# Tomato Live Dispatch

[![CI](https://github.com/MayankKandpal03/tomato-live-dispatch/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/MayankKandpal03/tomato-live-dispatch/actions/workflows/ci.yml)

A food delivery backend. A customer places an order, the restaurant prepares it, the system offers it to a nearby rider, and the customer tracks it live until delivery.

**Live API:** https://tomato-live-dispatch-production-e770ebb0.up.railway.app

- [API docs (Swagger)](https://tomato-live-dispatch-production-e770ebb0.up.railway.app/docs)
- [Health check](https://tomato-live-dispatch-production-e770ebb0.up.railway.app/health): is the process running?
- [Readiness check](https://tomato-live-dispatch-production-e770ebb0.up.railway.app/ready): are the database, Redis and worker ready?

There is no page at `/`, so a 404 there is normal. Payments, refunds and memberships are simulated. Use test data only.

## Features

- Accounts for customers, restaurants, riders and admins (JWT login)
- Restaurant menus with daily stock limits
- Safe order retries: repeating a request with the same key does not create a second order
- Payment confirmation through a signed webhook
- Automatic offers to nearby riders, with a 30 second time limit
- Live tracking with estimated arrival time (SSE and Socket.IO)
- 6-digit delivery code (OTP) to confirm handover
- Reviews, order support answers and admin checks
- Optional wider search during high demand and two-order batching (off by default)

## Tech stack

| Tool | Used for |
|---|---|
| Python 3.13, FastAPI | API |
| PostgreSQL, SQLAlchemy, Alembic | Permanent data and migrations |
| Redis | Rider locations, job queue, live updates, rate limits, OTPs |
| Docker Compose | Running everything together |
| pytest, Ruff, mypy, GitHub Actions | Tests and code checks |

## Run locally

You need Git, Bash, OpenSSL, [uv](https://docs.astral.sh/uv/) and Docker with Compose 2.24.4 or newer.

```bash
git clone https://github.com/MayankKandpal03/tomato-live-dispatch.git
cd tomato-live-dispatch
uv sync --locked
bash scripts/setup_local.sh      # creates .env, starts Postgres and Redis
docker compose up -d --build --wait
curl http://127.0.0.1:8000/ready
```

Open http://127.0.0.1:8000/docs. Run `docker compose down` to stop.

## Try one order

The local Docker setup turns demo mode on, so you do not need to sign payments yourself. In Swagger, paste a token into **Authorize** and switch tokens when you switch roles.

| Step | Who | Request |
|---|---|---|
| 1 | Anyone | `POST /api/demo/session` returns a customer, restaurant and rider with tokens |
| 2 | Rider | `POST /api/riders/{id}/location` with `{"lat":28.628,"lng":77.218}` |
| 3 | Customer | `GET /api/restaurants`, then `GET /api/restaurants/{id}/menu` |
| 4 | Customer | `POST /api/orders` with an `Idempotency-Key` header (any new unique text) |
| 5 | Customer | `POST /api/demo/orders/{id}/pay` |
| 6 | Restaurant | `POST /api/orders/{id}/status` with `ACCEPTED`, then `READY` |
| 7 | Rider | `GET /api/riders/{id}/offers`, then `POST /api/riders/{id}/offers/{offerId}/accept` |
| 8 | Rider | Set status to `PICKED_UP` |
| 9 | Rider | Send location `{"lat":28.6365,"lng":77.219}` |
| 10 | Customer | `GET /api/orders/{id}/otp` |
| 11 | Rider | Set status to `DELIVERED` with that `otp` |

A rider must have sent a location in the last 60 seconds to get an offer. If step 7 returns no offers, send the step 2 location again and wait a few seconds.

Order body for step 4:

```json
{"restaurant_id": "<id>", "items": [{"dish_id": "<id>", "quantity": 1}]}
```

Status body for steps 6, 8 and 11 (`otp` is only needed for `DELIVERED`):

```json
{"status": "DELIVERED", "otp": "123456"}
```

## Tests

```bash
uv run pytest -q
uv run ruff check .
uv run mypy app
```

Run `scripts/setup_local.sh` first, because the tests need Postgres and Redis.

A [recorded CI simulation](https://github.com/MayankKandpal03/tomato-live-dispatch/actions/runs/52123633361/job/161173991802) (commit `ef72bb6`) delivered 300 of 300 orders with zero capacity violations. It ran on a single GitHub Actions machine, so it does not measure the speed of the live Railway deployment.

## Reading guide

See [ARCHITECTURE.md](ARCHITECTURE.md) for how it works. To read the code, follow this order:

1. `app/main.py` and `app/worker.py`: what starts
2. `app/modules/orders/`: placing an order and changing its status
3. `app/modules/payments/`: the webhook
4. `app/modules/dispatch/`: choosing a rider
5. `app/modules/tracking/`: live updates