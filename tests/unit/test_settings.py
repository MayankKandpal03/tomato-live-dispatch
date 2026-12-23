# ADDED: Exercise the environment boundary with synthetic credentials.
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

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
        monkeypatch.delenv(name, raising=False)
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    return values


@pytest.fixture
def settings(env: dict[str, str]) -> Settings:
    return Settings(_env_file=None)


@pytest.fixture
def clock() -> AdjustableClock:
    return AdjustableClock()


def test_required_key(env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JWT_SECRET")
    with pytest.raises(ValidationError) as err:
        Settings(_env_file=None)
    assert "JWT_SECRET" in str(err.value)
    assert env["WEBHOOK_SECRET"] not in str(err.value)
    assert env["WEBHOOK_SECRET"] not in repr(err.value.errors())
    assert env["DATABASE_URL"] not in err.value.json()


@pytest.mark.parametrize(
    ("name", "invalid"),
    [
        ("DATABASE_URL", "postgresql://localhost/tomato_test"),
        ("REDIS_URL", "http://localhost:6379"),
        ("JWT_SECRET", "é" * 15),
        ("JWT_SECRET", " " * 32),
        ("WEBHOOK_SECRET", " "),
        ("ADMIN_EMAIL", "invalid"),
        ("ADMIN_PASSWORD", " "),
        ("WORKER_CONCURRENCY", "20"),
        ("OFFER_TIMEOUT_SECONDS", "0"),
        ("SUPPORT_LLM_TIMEOUT_SECONDS", "inf"),
        ("DISPATCH_RADIUS_KM", "nan"),
        ("DB_POOL_SIZE", "-1"),
        ("WEBHOOK_DUPLICATE_STATUS", "201"),
        ("CORS_ORIGINS", '["*"]'),
        ("CORS_ORIGINS", '["https://example.test/account"]'),
        ("CORS_ORIGINS", '["https://user:secret@example.test"]'),
        ("CORS_ORIGINS", '["https://example.test"] extra'),
    ],
)
def test_rejects_invalid_settings(
    env: dict[str, str], monkeypatch: pytest.MonkeyPatch, name: str, invalid: str
) -> None:
    monkeypatch.setenv(name, invalid)
    with pytest.raises(ValidationError) as err:
        Settings(_env_file=None)
    assert name in str(err.value)
    assert env["JWT_SECRET"] not in err.value.json()
    assert env["WEBHOOK_SECRET"] not in repr(err.value)


def test_settings_defaults_and_utf8_secret(
    env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("JWT_SECRET", "é" * 16)

    settings = Settings(_env_file=None)

    assert settings.JWT_SECRET.get_secret_value().encode() == ("é" * 16).encode()
    assert settings.WEBHOOK_SECRET.get_secret_value() == env["WEBHOOK_SECRET"]
    assert env["WEBHOOK_SECRET"] not in repr(settings)
    assert env["DATABASE_URL"] not in settings.model_dump_json()
    assert settings.CORS_ORIGINS == ["https://example.test"]
    assert settings.WEBHOOK_DUPLICATE_STATUS == 409
    assert not settings.EVAL_ENABLED
    assert not settings.SURGE_ENABLED
    assert not settings.BATCHING_ENABLED
    assert settings.ADMIN_EMAIL is settings.ADMIN_PASSWORD is None
    assert settings.LLM_PROVIDER is settings.LLM_MODEL is settings.LLM_API_KEY is None
    assert (settings.DB_POOL_SIZE, settings.WORKER_CONCURRENCY) == (20, 10)
    assert settings.STATEMENT_TIMEOUT_SECONDS == 5
    assert settings.LOCK_TIMEOUT_SECONDS == 3
    assert settings.IDLE_IN_TRANSACTION_SESSION_TIMEOUT_SECONDS == 10
    assert settings.LOG_LEVEL == "INFO"


def test_dotenv_status_and_environment_precedence(
    env: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("WEBHOOK_DUPLICATE_STATUS=200\n", encoding="utf-8")

    assert Settings().WEBHOOK_DUPLICATE_STATUS == 200

    monkeypatch.setenv("WEBHOOK_DUPLICATE_STATUS", "409")

    assert Settings().WEBHOOK_DUPLICATE_STATUS == 409


def test_clock_and_application_factory(
    env: dict[str, str],
    settings: Settings,
    clock: AdjustableClock,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.chdir(tmp_path)
    from app.main import asgi, create_app

    app = create_app(settings, clock)
    clock.advance(1)

    assert Clock().now().tzinfo is UTC
    assert app.state.settings is settings
    assert app.state.clock is clock
    assert app.state.clock.now() == datetime(2026, 12, 23, 0, 0, 1, tzinfo=UTC)
    assert asgi.state.settings.WEBHOOK_SECRET.get_secret_value() == env["WEBHOOK_SECRET"]
