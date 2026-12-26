# ADDED: A live process may still be waiting for dependencies or a migration.
import asyncio
from pathlib import Path

from alembic.script import ScriptDirectory
from asyncpg import PostgresError  # type: ignore[import-untyped]
from fastapi import APIRouter, Request
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from app.core.db import Database
from app.core.errors import AppError

router = APIRouter(tags=["Operations"])
HEARTBEAT = "worker:dispatch"
HEAD = ScriptDirectory(str(Path(__file__).resolve().parents[2] / "migrations")).get_current_head()


async def ready(db: Database, redis: Redis, seconds: int) -> bool:
    try:
        async with asyncio.timeout(seconds):
            return (
                HEAD is not None and await db.at_head(HEAD) and bool(await redis.exists(HEARTBEAT))
            )
    except (SQLAlchemyError, PostgresError, RedisError, OSError):
        return False


@router.get("/health", summary="Check process health")
async def health() -> dict[str, str]:
    """Public liveness probe. A healthy process can still be waiting for its database or worker."""
    return {"status": "ok"}


@router.get("/ready", summary="Check readiness")
async def readiness(request: Request) -> dict[str, str]:
    """
    Public probe. A 200 requires current migrations, Redis and a live dispatch heartbeat. Retry
    a 503 after the delay in `Retry-After`.
    """
    state = request.app.state
    if not await ready(state.db, state.redis, state.settings.statement_timeout_seconds):
        raise AppError("SERVICE_UNAVAILABLE", 503, "Service unavailable")
    return {"status": "ok"}
