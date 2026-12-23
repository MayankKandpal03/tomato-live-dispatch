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

type PositiveFinite = Annotated[float, Field(gt=0, allow_inf_nan=False)]

postgres_url = TypeAdapter(PostgresDsn)
redis_url = TypeAdapter(RedisDsn)
http_url = TypeAdapter(AnyHttpUrl)


class Settings(BaseSettings):
    # ADDED: Names match the deployment variables and validation locations.
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        case_sensitive=True,
        extra="ignore",
        hide_input_in_errors=True,
    )

    DATABASE_URL: SecretStr
    REDIS_URL: SecretStr
    JWT_SECRET: SecretStr
    JWT_TTL_MINUTES: PositiveInt = 60
    WEBHOOK_SECRET: SecretStr
    WEBHOOK_TOLERANCE_SECONDS: PositiveInt = 300
    WEBHOOK_DUPLICATE_STATUS: Literal[200, 409] = 409
    EVAL_ENABLED: bool = False
    ADMIN_EMAIL: EmailStr | None = None
    ADMIN_PASSWORD: SecretStr | None = None

    OFFER_TIMEOUT_SECONDS: PositiveInt = 30
    DISPATCH_RADIUS_KM: PositiveFinite = 5
    RIDER_OFFLINE_SECONDS: PositiveInt = 60
    REOFFER_COOLDOWN_SECONDS: PositiveInt = 60
    SPEED_KMPH: PositiveFinite = 22
    ROAD_FACTOR: PositiveFinite = 1.3

    LLM_PROVIDER: str | None = None
    LLM_API_KEY: SecretStr | None = None
    LLM_MODEL: str | None = None
    SUPPORT_LLM_TIMEOUT_SECONDS: PositiveFinite = 8

    RATE_LIMIT_ENABLED: bool = True
    SURGE_ENABLED: bool = False
    BATCHING_ENABLED: bool = False
    BATCH_MAX_EXTRA_M: PositiveInt = 200
    RUN_WORKER_IN_API: bool = False

    DB_POOL_SIZE: PositiveInt = 20
    WORKER_CONCURRENCY: PositiveInt = 10
    STATEMENT_TIMEOUT_SECONDS: PositiveInt = 5
    LOCK_TIMEOUT_SECONDS: PositiveInt = 3
    IDLE_IN_TRANSACTION_SESSION_TIMEOUT_SECONDS: PositiveInt = 10
    CORS_ORIGINS: Annotated[list[str], NoDecode] = Field(default_factory=list)
    LOG_LEVEL: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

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

    @field_validator("DATABASE_URL")
    @classmethod
    def validate_database_url(cls, value: SecretStr) -> SecretStr:
        if postgres_url.validate_python(value.get_secret_value()).scheme != "postgresql+asyncpg":
            raise ValueError("Use a postgresql+asyncpg URL")
        return value

    @field_validator("REDIS_URL")
    @classmethod
    def validate_redis_url(cls, value: SecretStr) -> SecretStr:
        redis_url.validate_python(value.get_secret_value())
        return value

    @field_validator("JWT_SECRET")
    @classmethod
    def validate_jwt_secret(cls, value: SecretStr) -> SecretStr:
        secret = value.get_secret_value()
        if not secret.strip() or len(secret.encode()) < 32:
            raise ValueError("Supply a signing key of at least 32 UTF-8 bytes")
        return value

    @field_validator("WEBHOOK_SECRET", "ADMIN_PASSWORD", "LLM_API_KEY")
    @classmethod
    def validate_nonblank_secret(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not value.get_secret_value().strip():
            raise ValueError("Supply a nonblank secret")
        return value

    @field_validator("WEBHOOK_DUPLICATE_STATUS", mode="before")
    @classmethod
    def parse_duplicate_status(cls, value: object) -> object:
        if isinstance(value, str) and value in {"200", "409"}:
            return int(value)
        return value

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def parse_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return json.loads(value)
        return value

    @field_validator("CORS_ORIGINS")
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
        if self.WORKER_CONCURRENCY >= self.DB_POOL_SIZE:
            raise ValueError("WORKER_CONCURRENCY must be less than DB_POOL_SIZE")
        return self
