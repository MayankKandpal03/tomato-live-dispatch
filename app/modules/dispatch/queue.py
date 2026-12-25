# ADDED: A failed wake-up is recovered from the durable due date.
import asyncio
from functools import partial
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
from app.modules.orders import repository as orders
from app.modules.orders.models import Order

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


type Message = tuple[bytes, dict[bytes, bytes]]


async def window(
    db: Database, redis: Redis, clock: Clock, settings: Settings, messages: list[Message]
) -> dict[UUID, routing.Proposal]:
    ready: dict[UUID, Order] = {}

    async def inspect(rows: list[Message]) -> None:
        for _, fields in rows:
            uid = UUID(fields[b"order_id"].decode())
            order = await db.transaction(partial(orders.get, uid=uid))
            if (
                order
                and service.available(order)
                and order.dispatch_attempts == int(fields[b"round_no"])
            ):
                ready[uid] = order

    await inspect(messages)
    # FIXED: Reuse the pressure check when dispatch can start immediately.
    levels: dict[UUID, routing.Proposal] = {}
    for order in ready.values():
        level = await routing.zone(db, redis, order, clock.now(), settings)
        if level == "surge":
            break
        levels[order.id] = (None, level)
    else:
        return levels
    deadline = asyncio.get_running_loop().time() + settings.surge_window_seconds
    start = len(messages)
    while len(messages) < settings.worker_concurrency:
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            break
        extra: Any = await redis.xreadgroup(
            GROUP,
            CONSUMER,
            {STREAM: ">"},
            count=settings.worker_concurrency - len(messages),
            block=max(1, min(500, int(remaining * 1000))),
        )
        if extra:
            messages.extend(extra[0][1])
    await inspect(messages[start:])
    priority = await routing.match_window(db, redis, settings, clock.now(), list(ready.values()))
    rank = {uid: i for i, uid in enumerate(priority)}
    messages.sort(key=lambda row: rank.get(UUID(row[1][b"order_id"].decode()), len(rank)))
    return priority


async def consume(db: Database, redis: Redis, clock: Clock, settings: Settings) -> bool:
    proposals: dict[UUID, routing.Proposal] = {}

    async def process(message: bytes, fields: dict[bytes, bytes]) -> bool:
        try:
            uid = UUID(fields[b"order_id"].decode())
            await dispatch(
                db, redis, clock, settings, uid, int(fields[b"round_no"]), proposals.get(uid)
            )
        except Exception as exc:
            logger.error("dispatch_failed", error=type(exc).__name__)
            info = await redis.xpending_range(STREAM, GROUP, message, message, 1)
            if not info or int(info[0]["times_delivered"]) < 5:
                return False
            await redis.xadd(
                STREAM + ":dlq", {"message_id": message, "reason": type(exc).__name__}, maxlen=1000
            )
            await redis.xack(STREAM, GROUP, message)
            return False
        await redis.xack(STREAM, GROUP, message)
        return True

    try:
        count = settings.worker_concurrency
        pending = await redis.xautoclaim(STREAM, GROUP, CONSUMER, 30000, count=count)
        messages = pending[1]
        if not messages:
            rows: Any = await redis.xreadgroup(
                GROUP, CONSUMER, {STREAM: ">"}, count=count, block=500
            )
            if not rows:
                # The retry delay is longer than the heartbeat TTL.
                return not await redis.xpending_range(STREAM, GROUP, "-", "+", 1)
            messages = rows[0][1]
        if settings.surge_enabled:
            try:
                proposals = await window(db, redis, clock, settings, messages)
            except (ValueError, KeyError, TypeError):
                # Malformed rows must still reach the dead-letter handler.
                pass
            outcomes = [await process(message, fields) for message, fields in messages]
        else:
            outcomes = await asyncio.gather(*(process(msg, fields) for msg, fields in messages))
        return all(outcomes)
    except ResponseError as exc:
        if "NOGROUP" not in str(exc):
            raise
        try:
            await redis.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
        except ResponseError as conflict:
            if "BUSYGROUP" not in str(conflict):
                raise
        return False
