# ADDED: All app imports run after the isolated test environment is ready.
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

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
