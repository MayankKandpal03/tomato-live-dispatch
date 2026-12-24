# UPDATED: Shared credentials and the adjustable clock live in conftest.
from datetime import UTC, datetime
from pathlib import Path

import pytest
from conftest import AdjustableClock
from pydantic import ValidationError

from app.core.clock import Clock
from app.core.config import Settings
from app.core.redis import redis_client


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
        ("DATABASE_URL", "postgresql+asyncpg://first:5432,second:5432/tomato_test"),
        ("DATABASE_URL", "postgresql+asyncpg://localhost/tomato_test?port=wrong"),
        ("DATABASE_URL", "postgresql+asyncpg://localhost:65536/tomato_test"),
        ("DATABASE_URL", "postgresql+asyncpg://invalid host/tomato_test"),
        ("REDIS_URL", "http://localhost:6379"),
        ("REDIS_URL", "redis://localhost:6379/0?db=wrong"),
        ("REDIS_URL", "redis://localhost/0?socket_timeout=inf"),
        ("REDIS_URL", "redis://localhost/0?socket_connect_timeout=inf"),
        ("REDIS_URL", "redis://localhost/0?socket_timeout=60"),
        ("REDIS_URL", "redis://invalid host:6379/0"),
        ("REDIS_URL", "unix://"),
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


# ADDED: A blank process credential must override a stale file credential.
def test_empty_process_secret_overrides_dotenv(
    env: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text(f"JWT_SECRET={env['JWT_SECRET']}\n", encoding="utf-8")
    monkeypatch.setenv("JWT_SECRET", "")

    with pytest.raises(ValidationError) as err:
        Settings(_env_file=dotenv)

    assert "JWT_SECRET" in str(err.value)
    assert env["JWT_SECRET"] not in err.value.json()


def test_empty_optional_values_override_dotenv(
    env: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        "ADMIN_EMAIL=\nADMIN_PASSWORD=\nLLM_PROVIDER=\nLLM_MODEL=\nLLM_API_KEY=stale-file-key\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("LLM_API_KEY", "")

    settings = Settings(_env_file=dotenv)

    assert settings.admin_email is settings.admin_password is None
    assert settings.llm_provider is settings.llm_model is settings.llm_api_key is None


def test_driver_urls_are_available_as_snake_case_fields(
    env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    database_url = (
        "postgresql+asyncpg://user:password@/tomato_test?host=first:5432&host=second:5432"
    )
    redis_url = "rediss://localhost:6380?db=1"
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("REDIS_URL", redis_url)

    settings = Settings(_env_file=None)

    assert settings.database_url.get_secret_value() == database_url
    assert settings.redis_url.get_secret_value() == redis_url


# ADDED: Inspect the client's actual pool options without connecting.
async def test_redis_timeouts(settings: Settings) -> None:
    async with redis_client(settings) as client:
        options = client.connection_pool.connection_kwargs
        assert options["socket_timeout"] == options["socket_connect_timeout"] == 2


def test_settings_defaults_and_utf8_secret(
    env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("JWT_SECRET", "é" * 16)

    settings = Settings(_env_file=None)

    assert settings.jwt_secret.get_secret_value().encode() == ("é" * 16).encode()
    assert settings.webhook_secret.get_secret_value() == env["WEBHOOK_SECRET"]
    assert env["WEBHOOK_SECRET"] not in repr(settings)
    assert env["DATABASE_URL"] not in settings.model_dump_json()
    assert settings.cors_origins == ["https://example.test"]
    assert settings.webhook_duplicate_status == 409
    assert not settings.eval_enabled
    assert not settings.surge_enabled
    assert not settings.batching_enabled
    assert settings.admin_email is settings.admin_password is None
    assert settings.llm_provider is settings.llm_model is settings.llm_api_key is None
    assert (settings.db_pool_size, settings.worker_concurrency) == (20, 10)
    assert settings.statement_timeout_seconds == 5
    assert settings.lock_timeout_seconds == 3
    assert settings.idle_in_transaction_session_timeout_seconds == 10
    assert settings.log_level == "INFO"


def test_dotenv_status_and_environment_precedence(
    env: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("WEBHOOK_DUPLICATE_STATUS=200\n", encoding="utf-8")

    assert Settings().webhook_duplicate_status == 200

    monkeypatch.setenv("WEBHOOK_DUPLICATE_STATUS", "409")

    assert Settings().webhook_duplicate_status == 409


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
    assert asgi.state.settings.webhook_secret.get_secret_value() == env["WEBHOOK_SECRET"]
