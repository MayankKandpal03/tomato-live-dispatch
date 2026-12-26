# ADDED: All app imports run after the isolated test environment is ready.
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from dotenv import dotenv_values
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from redis.asyncio import ConnectionPool
from sqlalchemy.engine import make_url

from app.core.clock import Clock
from app.core.config import Settings


class AdjustableClock(Clock):
    instant = datetime(2026, 12, 23, tzinfo=UTC)

    def now(self) -> datetime:
        return self.instant

    def advance(self, seconds: int) -> None:
        self.instant += timedelta(seconds=seconds)


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    return set_test_env(monkeypatch)


def set_test_env(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    values = {
        "DATABASE_URL": "postgresql+asyncpg://test:database-test-password@localhost/tomato_test",
        "REDIS_URL": "redis://:redis-test-password@localhost:6379/0",
        "JWT_SECRET": "test-signing-key-for-the-settings-tests",
        "WEBHOOK_SECRET": "test-webhook-key",
        "CORS_ORIGINS": '["https://example.test"]',
    }
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    return values


@pytest.fixture
def settings(env: dict[str, str]) -> Settings:
    return Settings(_env_file=None)


@pytest.fixture
def clock() -> AdjustableClock:
    return AdjustableClock()


@pytest.fixture
async def app(
    settings: Settings, clock: AdjustableClock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> AsyncIterator[FastAPI]:
    monkeypatch.chdir(tmp_path)
    from app.main import create_app

    application = create_app(settings, clock)
    async with application.router.lifespan_context(application):
        yield application


@pytest.fixture
async def api(app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


# ADDED: Check deployment names before replacing the app environment with synthetic secrets.
def service_urls() -> tuple[str, str]:
    values = {**dotenv_values(".env"), **os.environ}
    deployment = values.get("DATABASE_URL")
    database = values.get("TEST_DATABASE_URL")
    redis = values.get("TEST_REDIS_URL")
    if not deployment or not database or not redis:
        raise ValueError("Set DATABASE_URL, TEST_DATABASE_URL and TEST_REDIS_URL for tests")

    # FIXED: Never guess identities that asyncpg could load from PGDATABASE or PGUSER.
    deployed = make_url(deployment)
    test = make_url(database)
    for url in (deployed, test):
        if (
            not url.database
            or not url.username
            or {"database", "user", "dsn"}.intersection(url.query)
        ):
            raise ValueError("Specify separate database names and roles directly in both URLs")
    if (
        not (test.database or "").endswith("_test")
        or not (test.username or "").endswith("_test")
        or test.database == deployed.database
        or test.username == deployed.username
    ):
        raise ValueError("Use a separate _test database and _test role")

    namespace = ConnectionPool.from_url(redis).connection_kwargs.get("db", 0)
    deployed_redis = ConnectionPool.from_url(values.get("REDIS_URL") or "redis://localhost/0")
    if namespace <= 0 or namespace == deployed_redis.connection_kwargs.get("db", 0):
        raise ValueError("Use a separate nonzero Redis database")
    return database, redis


@pytest.fixture
def service_settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    database, redis = service_urls()
    set_test_env(monkeypatch)
    monkeypatch.setenv("DATABASE_URL", database)
    monkeypatch.setenv("REDIS_URL", redis)
    return Settings(_env_file=None)


# ADDED: Each business flow gets fresh profile IDs and a lifespan-managed application.
@pytest.fixture
async def client(service_settings: Settings, clock: AdjustableClock) -> AsyncIterator[AsyncClient]:
    from app.main import create_app

    service_settings.eval_enabled = True
    application = create_app(service_settings, clock)
    async with application.router.lifespan_context(application):
        async with AsyncClient(
            transport=ASGITransport(app=application), base_url="http://test"
        ) as http:
            yield http


@pytest.fixture
def state(client: AsyncClient):
    return client._transport.app.state


@pytest.fixture
async def cohort(client: AsyncClient, state) -> AsyncIterator[dict]:
    response = await client.post(
        "/api/eval/actors",
        json={
            "riders": 3,
            "restaurants": 2,
            "customers": 2,
            "near": {"lat": 28.61, "lng": 77.2},
            "rider_capacity": 2,
        },
    )
    assert response.status_code == 200, response.text
    actors = response.json()
    yield actors
    # ADDED: Only remove this test's own location entries.
    for rider in actors["riders"]:
        uid = rider["id"]
        await state.redis.zrem("riders:geo", uid)
        await state.redis.zrem("riders:last_seen", uid)
        await state.redis.delete(f"rider:{uid}:loc")


@pytest.fixture
def ping(client):
    async def send(rider, lat=28.61, lng=77.2, **kwargs):
        return await client.post(
            f"/api/riders/{rider['id']}/location",
            headers=bearer(rider),
            json={"lat": lat, "lng": lng, **kwargs},
        )

    return send


async def status_body(client, customer, path, status):
    body = {"status": status}
    if status == "DELIVERED":
        body["otp"] = (await client.get(path + "/otp", headers=bearer(customer))).json()["otp"]
    return body


def bearer(identity: dict) -> dict[str, str]:
    return {"Authorization": "Bearer " + identity["token"]}


# ADDED: Exercise the deployed wire shape with synthetic signed events.
@pytest.fixture
def pay(client: AsyncClient, clock: AdjustableClock, service_settings: Settings):
    import hmac
    import json
    from uuid import uuid4

    async def send(
        order: dict,
        *,
        event_id: str | None = None,
        amount: int | None = None,
        age: int = 0,
        valid: bool = True,
        event_type: str = "payment.succeeded",
    ):
        data = {"order_id": order["id"], "amount": order["total"] if amount is None else amount}
        raw = json.dumps(
            {"id": event_id or str(uuid4()), "type": event_type, "data": data}
        ).encode()
        stamp = int(clock.now().timestamp()) - age
        secret = service_settings.webhook_secret.get_secret_value()
        sig = hmac.new(secret.encode(), str(stamp).encode() + b"." + raw, "sha256").hexdigest()
        return await client.post(
            "/api/payments/webhook",
            content=raw if valid else raw + b" ",
            headers={"X-Signature": f"t={stamp},v1={sig}", "Content-Type": "application/json"},
        )

    return send


@pytest.fixture
def place(client: AsyncClient, cohort: dict):
    from uuid import uuid4

    async def create(**fields):
        r = await client.post(
            "/api/orders",
            headers=bearer(cohort["customers"][0]) | {"Idempotency-Key": str(uuid4())},
            json={
                "restaurant_id": cohort["restaurants"][0]["id"],
                "items": [{"name": "Roll", "quantity": 2, "price": 18000}],
                **fields,
            },
        )
        assert r.status_code == 201, r.text
        return r.json()

    return create


# ADDED: Reach READY through the same paid workflow the worker consumes.
@pytest.fixture
def ready_order(place, pay, client, cohort):
    async def create(**fields):
        order = await place(**fields)
        assert (await pay(order)).status_code == 200
        for status in ("ACCEPTED", "READY"):
            response = await client.post(
                f"/api/orders/{order['id']}/status",
                headers=bearer(cohort["restaurants"][0]),
                json={"status": status},
            )
            assert response.status_code == 200, response.text
        return response.json()

    return create


# ADDED: Exercise the worker and the public acceptance contract together.
@pytest.fixture
def assign(client, state):
    from uuid import UUID

    from app.modules.dispatch.matcher import dispatch

    async def send(order, rider, *, accept=True):
        await dispatch(state.db, state.redis, state.clock, state.settings, UUID(order["id"]), 0)
        path = f"/api/riders/{rider['id']}/offers"
        result = await client.get(path, headers=bearer(rider))
        offer = next(o for o in result.json()["offers"] if o["order_id"] == order["id"])
        url = path + "/" + offer["offer_id"] + "/accept"
        if accept:
            response = await client.post(url, headers=bearer(rider))
            assert response.status_code == 200, response.text
        return url

    return send
