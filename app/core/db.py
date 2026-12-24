# ADDED: One engine per process, one session per operation or retry.
import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from secrets import randbelow

from alembic.runtime.migration import MigrationContext
from asyncpg import PostgresError  # type: ignore[import-untyped]
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.core.config import Settings
from app.core.errors import AppError


class Base(DeclarativeBase):
    pass


class Database:
    def __init__(self, settings: Settings) -> None:
        self.engine = create_async_engine(
            settings.database_url.get_secret_value(),
            pool_pre_ping=True,
            pool_size=settings.db_pool_size,
            max_overflow=0,
            pool_timeout=settings.statement_timeout_seconds,
            connect_args={
                "timeout": settings.statement_timeout_seconds,
                "server_settings": {
                    "statement_timeout": f"{settings.statement_timeout_seconds}s",
                    "lock_timeout": f"{settings.lock_timeout_seconds}s",
                    "idle_in_transaction_session_timeout": (
                        f"{settings.idle_in_transaction_session_timeout_seconds}s"
                    ),
                },
            },
        )
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    async def session(self) -> AsyncIterator[AsyncSession]:
        async with self.sessions() as session:
            yield session

    async def at_head(self, head: str) -> bool:
        async with self.engine.connect() as connection:
            heads = await connection.run_sync(
                lambda conn: MigrationContext.configure(conn).get_current_heads()
            )
            return heads == (head,)

    async def transaction[T](self, work: Callable[[AsyncSession], Awaitable[T]]) -> T:
        """Run database work only. Publish or call other services after this returns."""
        for attempt in range(4):
            try:
                async with self.sessions.begin() as session:
                    return await work(session)
            except DBAPIError as exc:
                state = getattr(exc.orig, "sqlstate", None)
                if state == "23514":
                    raise AppError("CAPACITY_EXCEEDED", 409, "Capacity exceeded") from exc
                if state == "23505":
                    raise AppError("CONFLICT", 409, "Resource already exists") from exc
                if exc.connection_invalidated or state in {"55P03", "57014"}:
                    break
                if state not in {"40P01", "40001"}:
                    raise
                # The transaction context has rolled back and closed this session.
                if attempt < 3:
                    await asyncio.sleep(randbelow(100) / 1000)
            except (OSError, PoolTimeout, PostgresError):
                break
        raise AppError("SERVICE_UNAVAILABLE", 503, "Database unavailable")
