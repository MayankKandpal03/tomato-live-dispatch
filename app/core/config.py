import json
from typing import Annotated, Any, Literal, Self

from pydantic import (
    AnyHttpUrl,
    EmailStr,
    Field,
    PositiveInt,
    PostgresDsn,
    RedisDsn,
    SecretStr,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_core import InitErrorDetails, PydanticCustomError
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from redis.asyncio import ConnectionPool
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

type PositiveFinite = Annotated[float, Field(gt=0, allow_inf_nan=False)]

http_url = TypeAdapter(AnyHttpUrl)
postgres_dsn = TypeAdapter(PostgresDsn)
redis_dsn = TypeAdapter(RedisDsn)


class Settings(BaseSettings):
    # UPDATED: Keep deployment names in validation errors and snake_case in Python.
    model_config = SettingsConfigDict(
        alias_generator=str.upper,
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
        hide_input_in_errors=True,
    )

    database_url: SecretStr
    redis_url: SecretStr
    jwt_secret: SecretStr
    jwt_ttl_minutes: PositiveInt = 60
    webhook_secret: SecretStr
    webhook_tolerance_seconds: PositiveInt = 300
    webhook_duplicate_status: Literal[200, 409] = 409
    eval_enabled: bool = False
    demo_enabled: bool = False
    admin_email: EmailStr | None = None
    admin_password: SecretStr | None = None

    offer_timeout_seconds: PositiveInt = 30
    dispatch_radius_km: PositiveFinite = 5
    rider_offline_seconds: PositiveInt = 60
    reoffer_cooldown_seconds: PositiveInt = 60
    speed_kmph: PositiveFinite = 22
    road_factor: PositiveFinite = 1.3
    dispatch_buffer_seconds: PositiveInt = 60
    first_mile_seconds: PositiveInt = 180
    pickup_wait_seconds: PositiveInt = 60
    handover_seconds: PositiveInt = 60

    cloudflare_account_id: str | None = None
    llm_provider: str | None = None
    llm_api_key: SecretStr | None = None
    llm_model: str | None = None
    support_llm_timeout_seconds: PositiveFinite = 8

    geocoder_url: AnyHttpUrl | None = None
    geocoder_countries: str = Field(default="in", pattern=r"^([a-z]{2}(,[a-z]{2})*)?$")
    rate_limit_enabled: bool = True
    surge_enabled: bool = False
    surge_window_seconds: float = Field(default=1.0, gt=0, le=2)
    batching_enabled: bool = False
    run_worker_in_api: bool = False

    db_pool_size: PositiveInt = 20
    worker_concurrency: PositiveInt = 10
    statement_timeout_seconds: PositiveInt = 5
    lock_timeout_seconds: PositiveInt = 3
    idle_in_transaction_session_timeout_seconds: PositiveInt = 10
    cors_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    def __init__(self, **values: Any) -> None:
        try:
            super().__init__(**values)
        except ValidationError as error:
            # ADDED: Errors for missing keys can carry the entire input mapping.
            issues = [
                InitErrorDetails(
                    type=PydanticCustomError(issue["type"], issue["msg"]),
                    loc=issue["loc"],
                    input=None,
                )
                for issue in error.errors(include_input=False, include_context=False)
            ]
        else:
            return
        raise ValidationError.from_exception_data("Settings", issues, hide_input=True)

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: SecretStr) -> SecretStr:
        # FIXED: Exercise the dialect's own URL parsing without creating an engine.
        raw_url = value.get_secret_value()
        try:
            url = make_url(raw_url)
            if url.drivername != "postgresql+asyncpg" or "," in (url.host or ""):
                raise ValueError
            # FIXED: SQLAlchemy also accepts URLs whose hosts are supplied in the query.
            if url.host:
                postgres_dsn.validate_python(raw_url)
            dialect = url.get_dialect()()
            _, arguments = dialect.create_connect_args(url)
            if not arguments.get("host"):
                raise ValueError
        except (ArgumentError, TypeError, ValueError):
            raise ValueError("Supply a valid postgresql+asyncpg connection URL") from None
        return value

    @field_validator("redis_url")
    @classmethod
    def validate_redis_url(cls, value: SecretStr) -> SecretStr:
        # FIXED: Pool construction parses URL options without opening a connection.
        raw_url = value.get_secret_value()
        try:
            redis_dsn.validate_python(raw_url)
            options = ConnectionPool.from_url(raw_url).connection_kwargs
        except (TypeError, ValueError):
            raise ValueError("Supply a valid Redis connection URL") from None
        # FIXED: Redis URL options take precedence over the client's finite timeouts.
        if "socket_timeout" in options or "socket_connect_timeout" in options:
            raise ValueError("Remove socket timeout overrides from REDIS_URL")
        return value

    @field_validator("jwt_secret")
    @classmethod
    def validate_jwt_secret(cls, value: SecretStr) -> SecretStr:
        secret = value.get_secret_value()
        if not secret.strip() or len(secret.encode()) < 32:
            raise ValueError("Supply a signing key of at least 32 UTF-8 bytes")
        return value

    # FIXED: Apply empty-value handling after source precedence and only to optional fields.
    @field_validator(
        "geocoder_url",
        "admin_email",
        "admin_password",
        "llm_provider",
        "llm_model",
        "llm_api_key",
        mode="before",
    )
    @classmethod
    def parse_optional_value(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator("webhook_secret", "admin_password", "llm_api_key")
    @classmethod
    def validate_nonblank_secret(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not value.get_secret_value().strip():
            raise ValueError("Supply a nonblank secret")
        return value

    @field_validator("webhook_duplicate_status", mode="before")
    @classmethod
    def parse_duplicate_status(cls, value: object) -> object:
        if isinstance(value, str) and value in {"200", "409"}:
            return int(value)
        return value

    @field_validator("cors_origins", mode="before")
    @classmethod
    def parse_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return json.loads(value)
        return value

    @field_validator("cors_origins")
    @classmethod
    def validate_origins(cls, origins: list[str]) -> list[str]:
        canonical_origins = []
        for origin in origins:
            url = http_url.validate_python(origin)
            if (
                not origin.startswith(("http://", "https://"))
                or "*" in origin
                or url.username is not None
                or url.password is not None
                or url.path not in (None, "/")
                or url.query is not None
                or url.fragment is not None
            ):
                raise ValueError("Supply explicit HTTP(S) origins without credentials or paths")
            canonical_origins.append(str(url).removesuffix("/"))
        return canonical_origins

    @model_validator(mode="after")
    def validate_pool_capacity(self) -> Self:
        if self.worker_concurrency >= self.db_pool_size:
            raise ValueError("WORKER_CONCURRENCY must be less than DB_POOL_SIZE")
        return self
