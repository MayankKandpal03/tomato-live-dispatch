# ADDED: Probe a private schema so the public revision never changes under other tests.
import asyncio
import socket
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from conftest import service_urls
from fastapi import FastAPI
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy import Connection, event, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlalchemy.schema import CreateSchema, DropSchema

from app.core.config import Settings
from app.core.errors import AppError
from app.core.probes import HEAD


@pytest.fixture
def outage() -> str | None:
    return None


@pytest.fixture
def settings(service_settings: Settings, outage: str | None) -> Iterator[Settings]:
    if outage is None:
        yield service_settings
        return

    # An unlistened socket reserves the port without touching another process.
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        port = unused.getsockname()[1]
        if outage == "postgres":
            service_settings.database_url = SecretStr(
                f"postgresql+asyncpg://tomato_test@127.0.0.1:{port}/tomato_test"
            )
        else:
            service_settings.redis_url = SecretStr(f"redis://127.0.0.1:{port}/15")
        yield service_settings


class Schema:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    # UPDATED: A deploy can finish its DDL before its transaction commits.
    def migrate(self, connection: Connection) -> None:
        config = Config(Path(__file__).resolve().parents[2] / "alembic.ini")
        config.attributes["connection"] = connection
        command.upgrade(config, "head")

    async def upgrade(self) -> None:
        async with self.engine.begin() as connection:
            await connection.run_sync(self.migrate)


@pytest.fixture
async def behind_head(app: FastAPI) -> AsyncIterator[Schema]:
    name = "probe_" + uuid4().hex
    engine = app.state.db.engine
    schema = Schema(engine)

    # Every connection in this app must see only the temporary schema.
    @event.listens_for(engine.sync_engine, "do_connect")
    def set_schema(_: object, __: object, args: list, params: dict) -> None:
        params["server_settings"]["search_path"] = name

    async with engine.begin() as connection:
        await connection.execute(CreateSchema(name))
    try:
        async with engine.connect() as connection:
            heads = await connection.run_sync(
                lambda conn: MigrationContext.configure(conn).get_current_heads()
            )
            assert heads == ()
        yield schema
    finally:
        try:
            await schema.upgrade()
        finally:
            async with engine.begin() as connection:
                await connection.execute(DropSchema(name, cascade=True))


async def test_revision_gate(api: AsyncClient, behind_head: Schema, app) -> None:
    await app.state.redis.set("worker:dispatch", "ok", ex=30)
    assert (await api.get("/health")).status_code == 200
    assert (await api.get("/ready")).status_code == 503
    await behind_head.upgrade()
    assert (await api.get("/ready")).status_code == 200


# ADDED: The second deploy must wait before trying to create alembic_version.
async def test_overlapping_first_upgrades(behind_head: Schema, app: FastAPI) -> None:
    waiting = text(
        "SELECT locktype FROM pg_locks WHERE NOT granted "
        "AND pg_backend_pid() = ANY(pg_blocking_pids(pid))"
    )
    async with asyncio.TaskGroup() as tasks, behind_head.engine.begin() as first:
        await first.run_sync(behind_head.migrate)
        tasks.create_task(behind_head.upgrade())
        async with asyncio.timeout(5):
            while (lock := await first.scalar(waiting)) is None:  # noqa: ASYNC110 - PostgreSQL
                await asyncio.sleep(0.01)
        assert lock == "advisory"
    assert await app.state.db.at_head(HEAD)


async def test_wrong_marketplace_schema(api: AsyncClient, behind_head: Schema, app) -> None:
    # The fixture owns a temporary schema. Simulate an incompatible revision with the same ID.
    await behind_head.upgrade()
    await app.state.redis.set("worker:dispatch", "ok", ex=30)
    assert (await api.get("/ready")).status_code == 200
    async with behind_head.engine.begin() as connection:
        await connection.execute(text("ALTER TABLE users RENAME COLUMN vehicle TO legacy_vehicle"))
    assert (await api.get("/ready")).status_code == 503
    response = await api.post(
        "/api/auth/login", json={"email": "test@example.com", "password": "x"}
    )
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "SERVICE_UNAVAILABLE"
    assert "vehicle" not in response.text


@pytest.mark.parametrize("outage", ["postgres", "redis"])
async def test_unavailable(api: AsyncClient, app: FastAPI, outage: str) -> None:
    if outage == "postgres":
        assert await app.state.redis.ping()

        async def query(session: AsyncSession) -> None:
            await session.execute(text("SELECT 1"))

        with pytest.raises(AppError) as caught:
            await app.state.db.transaction(query)
        assert caught.value.http_status == 503
    else:
        async with app.state.db.engine.connect() as connection:
            assert await connection.scalar(text("SELECT 1")) == 1
    assert (await api.get("/health")).status_code == 200
    response = await api.get("/ready")
    assert response.status_code == 503
    assert response.headers["retry-after"] == "1"
    assert response.json()["error"] == {
        "code": "SERVICE_UNAVAILABLE",
        "message": "Service unavailable",
        "request_id": response.headers["x-request-id"],
        "details": {},
    }


async def test_public_probes(api: AsyncClient, settings: Settings, app) -> None:
    await app.state.redis.set("worker:dispatch", "ok", ex=30)
    assert (await api.get("/ready")).status_code == 200
    assert (await api.get("/docs")).status_code == 200
    schema = await api.get("/openapi.json")
    assert schema.status_code == 200
    assert {"/health", "/ready", "/metrics"} <= schema.json()["paths"].keys()
    metrics = await api.get("/metrics?token=private", headers={"Authorization": "Bearer hidden"})
    assert metrics.status_code == 200
    assert metrics.headers["content-type"].startswith("text/plain")
    assert "python_info" in metrics.text
    for secret in (
        settings.database_url,
        settings.redis_url,
        settings.jwt_secret,
        settings.webhook_secret,
    ):
        assert secret.get_secret_value() not in metrics.text
    assert "private" not in metrics.text and "hidden" not in metrics.text
    assert not any(label in metrics.text for label in ("token=", "password=", "authorization="))


async def test_session_per_task(app: FastAPI) -> None:
    async def read() -> AsyncSession:
        async with app.state.db.sessions() as session:
            result = await session.execute(
                text(
                    "SELECT current_setting('statement_timeout'), current_setting('lock_timeout'), "
                    "current_setting('idle_in_transaction_session_timeout')"
                )
            )
            assert result.one() == ("5s", "3s", "10s")
            assert not session.sync_session.expire_on_commit
        return session

    first, second = await asyncio.gather(read(), read())
    assert first is not second


async def test_retry_commits_once(app: FastAPI, behind_head: Schema) -> None:
    sessions = []
    async with behind_head.engine.begin() as connection:
        await connection.execute(text("CREATE TABLE writes (attempt int)"))

    async def work(session: AsyncSession) -> int:
        sessions.append(session)
        await session.execute(text("INSERT INTO writes VALUES (:n)"), {"n": len(sessions)})
        if len(sessions) == 1:
            await session.execute(text("DO $$ BEGIN RAISE SQLSTATE '40001'; END $$"))
        return len(sessions)

    assert await app.state.db.transaction(work) == 2
    assert sessions[0] is not sessions[1]
    async with behind_head.engine.connect() as connection:
        assert (await connection.scalars(text("SELECT attempt FROM writes"))).all() == [2]


@pytest.mark.parametrize(
    ("statement", "status", "code", "attempts"),
    [
        ("DO $$ BEGIN RAISE SQLSTATE '40P01'; END $$", 503, "SERVICE_UNAVAILABLE", 4),
        ("DO $$ BEGIN RAISE SQLSTATE '40001'; END $$", 503, "SERVICE_UNAVAILABLE", 4),
        ("DO $$ BEGIN RAISE SQLSTATE '23514'; END $$", 409, "CAPACITY_EXCEEDED", 1),
        ("DO $$ BEGIN RAISE SQLSTATE '23505'; END $$", 409, "CONFLICT", 1),
        ("DO $$ BEGIN RAISE SQLSTATE '55P03'; END $$", 503, "SERVICE_UNAVAILABLE", 1),
    ],
)
async def test_transaction_errors(
    app: FastAPI, statement: str, status: int, code: str, attempts: int
) -> None:
    sessions = []

    async def work(session: AsyncSession) -> None:
        sessions.append(session)
        await session.execute(text(statement))

    with pytest.raises(AppError) as caught:
        await app.state.db.transaction(work)
    assert (caught.value.http_status, caught.value.code) == (status, code)
    assert len(set(sessions)) == len(sessions) == attempts


@pytest.mark.parametrize(
    ("deployment", "test"),
    [
        ("postgresql+asyncpg://live@host", "postgresql+asyncpg://app_test@host/staging_test"),
        ("postgresql+asyncpg://host/live", "postgresql+asyncpg://app_test@host/staging_test"),
        ("postgresql://live@host/live", "postgresql+asyncpg://app_test@host/live"),
        ("postgresql://live@host/live_test", "postgresql+asyncpg://app_test@other/live_test"),
        ("postgresql://live@host/live", "postgresql+asyncpg://live@host/app_test"),
        (
            "postgresql://live@host/live",
            "postgresql+asyncpg://app_test@host/app_test?database=live",
        ),
    ],
)
def test_unsafe_database(monkeypatch: pytest.MonkeyPatch, deployment: str, test: str) -> None:
    # ADDED: asyncpg can infer omitted identities from libpq environment variables.
    monkeypatch.setenv("PGDATABASE", "staging_test")
    monkeypatch.setenv("PGUSER", "app_test")
    monkeypatch.setenv("DATABASE_URL", deployment)
    monkeypatch.setenv("TEST_DATABASE_URL", test)
    monkeypatch.setenv("TEST_REDIS_URL", "redis://localhost/15")
    with pytest.raises(ValueError, match="separate"):
        service_urls()


def test_shared_redis(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://live@host/live")
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql+asyncpg://app_test@host/app_test")
    monkeypatch.setenv("REDIS_URL", "redis://host/2")
    monkeypatch.setenv("TEST_REDIS_URL", "redis://host/15?db=2")
    with pytest.raises(ValueError, match="Redis"):
        service_urls()


async def test_worker_readiness(app, api):
    await app.state.redis.delete("worker:dispatch")
    assert (await api.get("/ready")).status_code == 503
    await app.state.redis.set("worker:dispatch", "ok", ex=10)
    assert (await api.get("/ready")).status_code == 200
    body = (await api.get("/metrics")).text
    for metric in (
        "dispatch_pending",
        "dispatch_lag",
        "ready_to_offer_seconds",
        "offer_to_accept_seconds",
        "tracking_connections",
        "support_answers_total",
        "dispatch_offers_total",
    ):
        assert metric in body


async def test_inline_worker_lifecycle(service_settings, clock, monkeypatch):
    from app import worker
    from app.main import create_app

    started = asyncio.Event()
    finished = asyncio.Event()

    async def run(stop, *args):
        started.set()
        await stop.wait()
        finished.set()

    service_settings.run_worker_in_api = True
    monkeypatch.setattr(worker, "run_worker", run)
    api = create_app(service_settings, clock)
    async with api.router.lifespan_context(api):
        await asyncio.wait_for(started.wait(), 1)
        assert not finished.is_set()
    assert finished.is_set()
