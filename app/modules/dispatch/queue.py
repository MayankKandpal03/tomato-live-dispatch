# ADDED: A failed wake-up is recovered from the durable due date.
import asyncio
from typing import Any
from uuid import UUID, uuid4

from redis.asyncio import Redis
from redis.exceptions import RedisError, ResponseError

from app.core.clock import Clock
from app.core.config import Settings
from app.core.db import Database
from app.core.logging import logger
from app.modules.dispatch import repository, routing, service
from app.modules.dispatch.matcher import dispatch
from app.modules.dispatch.models import OfferStatus

STREAM = "stream:dispatch"
GROUP = "dispatchers"
CONSUMER = str(uuid4())


async def enqueue(redis: Redis, uid: UUID, attempt: int) -> None:
    try:
        await redis.xadd(STREAM, {"order_id": str(uid), "round_no": str(attempt)}, maxlen=10000)
    except RedisError:
        logger.warning("dispatch_enqueue_failed", order_id=str(uid))


async def reconcile(db: Database, redis: Redis, clock: Clock) -> None:
    tasks = await db.transaction(lambda s: repository.claim(s, clock.now()))
    if tasks:
        async with redis.pipeline(transaction=False) as pipe:
            for uid, attempt in tasks:
                pipe.xadd(STREAM, {"order_id": str(uid), "round_no": str(attempt)}, maxlen=10000)
            await pipe.execute()


async def expire(db: Database, redis: Redis) -> None:
    for uid, offer_id in await db.transaction(repository.expired):
        _, attempt = await service.respond(db, offer_id, OfferStatus.EXPIRED, order_id=uid)
        if attempt is not None:
            await enqueue(redis, uid, attempt)


async def consume(db: Database, redis: Redis, clock: Clock, settings: Settings) -> None:
    async def process(message: bytes, fields: dict[bytes, bytes]) -> None:
        try:
            uid = UUID(fields[b"order_id"].decode())
            await dispatch(db, redis, clock, settings, uid, int(fields[b"round_no"]))
        except Exception as exc:
            logger.error("dispatch_failed", error=type(exc).__name__)
            info = await redis.xpending_range(STREAM, GROUP, message, message, 1)
            if not info or int(info[0]["times_delivered"]) < 5:
                return
            await redis.xadd(
                STREAM + ":dlq", {"message_id": message, "reason": type(exc).__name__}, maxlen=1000
            )
        await redis.xack(STREAM, GROUP, message)

    try:
        count = settings.worker_concurrency
        pending = await redis.xautoclaim(STREAM, GROUP, CONSUMER, 30000, count=count)
        messages = pending[1]
        if not messages:
            rows: Any = await redis.xreadgroup(
                GROUP, CONSUMER, {STREAM: ">"}, count=count, block=500
            )
            if not rows:
                return
            messages = rows[0][1]
        if settings.surge_enabled and len(messages) > 1:
            now = clock.now()
            try:
                priorities = await asyncio.gather(
                    *(
                        routing.priority(
                            db, redis, settings, now, UUID(fields[b"order_id"].decode())
                        )
                        for _, fields in messages
                    )
                )
            except (ValueError, KeyError, TypeError):
                # Malformed rows must still pass through the normal dead-letter handler.
                priorities = []
            if priorities:
                for _, (message, fields) in sorted(zip(priorities, messages, strict=True)):
                    await process(message, fields)
                return
        await asyncio.gather(*(process(msg, fields) for msg, fields in messages))
    except ResponseError as exc:
        if "NOGROUP" not in str(exc):
            raise
        try:
            await redis.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
        except ResponseError as conflict:
            if "BUSYGROUP" not in str(conflict):
                raise
