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
from app.modules.riders.location_store import FREED, positions

STREAM = "stream:dispatch"
GROUP = "dispatchers"
CONSUMER = str(uuid4())


async def enqueue(redis: Redis, uid: UUID, attempt: int) -> None:
    try:
        await redis.xadd(STREAM, {"order_id": str(uid), "round_no": str(attempt)}, maxlen=10000)
    except RedisError:
        logger.warning("dispatch_enqueue_failed", order_id=str(uid))


async def reconcile(db: Database, redis: Redis, clock: Clock) -> None:
    # If the consumer is behind, replaying every outstanding round every five
    # seconds can fill the stream with duplicates faster than it can drain.
    if await redis.exists(STREAM):
        groups = await redis.xinfo_groups(STREAM)
        if any(g["name"] == GROUP.encode() and (g.get("lag") or 0) >= 50 for g in groups):
            return
    tasks = await db.transaction(lambda s: repository.claim(s, clock.now()))
    if tasks:
        async with redis.pipeline(transaction=False) as pipe:
            for uid, attempt in tasks:
                pipe.xadd(STREAM, {"order_id": str(uid), "round_no": str(attempt)}, maxlen=10000)
            await pipe.execute()


# ADDED: A missed hint only delays the next match until the durable retry time.
async def wake(db: Database, redis: Redis, clock: Clock, settings: Settings) -> None:
    freed: Any = await redis.spop(FREED, 200)
    if not freed:
        return
    riders = {UUID(uid.decode()) for uid in freed}
    now = clock.now()
    seconds = settings.rider_offline_seconds
    samples = await positions(redis, riders, now, seconds)
    points = {uid: p.point for uid, p in samples.items() if p.fresh(now, seconds)}
    if points:
        radius = max(settings.dispatch_radius_km * 1000, 8000 if settings.surge_enabled else 0)
        await db.transaction(lambda s: repository.wake(s, now, points, radius))


async def expire(db: Database, redis: Redis) -> None:
    for uid, offer_id in await db.transaction(repository.expired):
        _, attempt = await service.respond(db, offer_id, OfferStatus.EXPIRED, order_id=uid)
        if attempt is not None:
            await enqueue(redis, uid, attempt)


type Message = tuple[bytes, dict[bytes, bytes]]


async def window(
    db: Database,
    redis: Redis,
    clock: Clock,
    settings: Settings,
    messages: list[Message],
) -> tuple[dict[UUID, Order], dict[UUID, routing.Proposal]]:
    ready: dict[UUID, Order] = {}

    async def inspect(rows: list[Message]) -> None:
        if not rows:
            return
        ids = [UUID(fields[b"order_id"].decode()) for _, fields in rows]
        snapshots = await db.transaction(partial(orders.by_ids, ids=ids))
        for uid, (_, fields) in zip(ids, rows, strict=True):
            order = snapshots.get(uid)
            if (
                order
                and service.available(order)
                and order.dispatch_attempts == int(fields[b"round_no"])
            ):
                ready[uid] = order

    await inspect(messages)
    if not settings.surge_enabled or not ready:
        return ready, {}
    # FIXED: A slow zone query must not serialize the rest of this bounded batch.
    levels = await asyncio.gather(
        *(routing.zone(db, redis, order, clock.now(), settings) for order in ready.values())
    )
    if "surge" not in levels:
        return ready, {uid: (None, level) for uid, level in zip(ready, levels, strict=True)}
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
    return ready, priority


async def consume(db: Database, redis: Redis, clock: Clock, settings: Settings) -> bool:
    proposals: dict[UUID, routing.Proposal] = {}
    ready: dict[UUID, Order] | None = None

    async def process(message: bytes, fields: dict[bytes, bytes]) -> bool:
        try:
            uid = UUID(fields[b"order_id"].decode())
            await dispatch(
                db, redis, clock, settings, uid, int(fields[b"round_no"]), proposals.get(uid), ready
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
        try:
            ready, proposals = await window(db, redis, clock, settings, messages)
        except Exception as exc:
            # Keep per-message retries and dead lettering if the shared lookup fails.
            logger.warning("dispatch_batch_fallback", error=type(exc).__name__)
        # Only greedy matches need to commit in priority order.
        if any(candidate is not None for candidate, _ in proposals.values()):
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
