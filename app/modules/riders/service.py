# ADDED: A signed rider can update only their own location.
from datetime import datetime
from uuid import UUID

from prometheus_client import Counter
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.errors import AppError
from app.modules.auth.schemas import Actor
from app.modules.riders import location_store
from app.modules.riders.schemas import Ping

pings = Counter("rider_pings", "Successful rider pings")


def check_rider(uid: UUID, actor: Actor) -> None:
    if uid != actor.id:
        raise AppError("FORBIDDEN", 403, "Access denied")


async def ping(redis: Redis, actor: Actor, data: Ping, now: datetime, offline_seconds: int) -> None:
    try:
        await location_store.store(redis, actor.id, data, now, offline_seconds)
    except RedisError as exc:
        raise AppError("SERVICE_UNAVAILABLE", 503, "Location store unavailable") from exc
    pings.inc()
