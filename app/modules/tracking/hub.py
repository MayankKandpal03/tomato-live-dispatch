# ADDED: Only wake interested viewers. No positions or tokens travel over Pub/Sub.
import asyncio
import json
from collections import defaultdict
from collections.abc import Awaitable, Callable
from uuid import UUID

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core import metrics
from app.core.clock import Clock
from app.core.db import Database
from app.core.logging import logger
from app.core.redis import tracking_channel
from app.modules.orders import repository as orders
from app.modules.orders.models import Order
from app.modules.riders.location_store import FREED
from app.modules.tracking import repository

# ADDED: Every committed event that returns a slot to a rider.
RELEASES = {
    "DELIVERED",
    "CANCELLED",
    "OFFER_CANCELLED",
    "OFFER_DECLINED",
    "OFFER_EXPIRED",
    "OFFER_REPLACED",
}


async def relay(db: Database, redis: Redis, clock: Clock) -> None:
    events = await db.transaction(repository.unpublished)
    if not events:
        return
    channel = tracking_channel(redis)
    async with redis.pipeline(transaction=False) as pipe:
        for item in events:
            pipe.publish(channel, str(item.order_id))
            if item.type in RELEASES and item.data.get("rider_id"):
                pipe.sadd(FREED, item.data["rider_id"])
            if item.type.startswith("OFFER_") or item.type == "ASSIGNED":
                pipe.publish(
                    channel,
                    json.dumps({"order_id": str(item.order_id), "type": item.type, **item.data}),
                )
        await pipe.execute()
    await db.transaction(lambda s: repository.published(s, [e.id for e in events], clock.now()))


class Hub:
    def __init__(
        self, db: Database, redis: Redis, notify: Callable[[dict[str, str]], Awaitable[None]]
    ) -> None:
        self.db = db
        self.redis = redis
        self.notify = notify
        self.watchers: dict[str, set[asyncio.Event]] = defaultdict(set)
        self.waiting: dict[UUID, list[asyncio.Future[Order | None]]] = defaultdict(list)

    async def listen(self) -> None:
        while True:
            try:
                async with self.redis.pubsub() as bus:
                    await bus.subscribe(tracking_channel(self.redis))
                    while True:
                        message = await bus.get_message(timeout=1)
                        if not message or message["type"] != "message":
                            continue
                        key = message["data"].decode()
                        if key.startswith("{"):
                            data = json.loads(key)
                            kind = data["type"]
                            metrics.offers.labels(
                                "ACCEPTED" if kind == "ASSIGNED" else kind.removeprefix("OFFER_")
                            ).inc()
                            if "seconds" in data:
                                timing = (
                                    metrics.accept_time
                                    if kind == "ASSIGNED"
                                    else metrics.ready_time
                                )
                                timing.observe(data["seconds"])
                            if kind != "ASSIGNED":
                                await self.notify(data)
                            continue
                        for event in self.watchers.get(key, ()):
                            event.set()
            except (RedisError, OSError):
                logger.warning("tracking_reconnecting")
                await asyncio.sleep(2)

    async def latest(self, uid: UUID) -> Order | None:
        # Batch primary reads just before releasing positions to viewers.
        future: asyncio.Future[Order | None] = asyncio.get_running_loop().create_future()
        if not self.waiting:
            asyncio.get_running_loop().call_later(0.04, self.start_batch)
        self.waiting[uid].append(future)
        return await future

    def start_batch(self) -> None:
        asyncio.create_task(self.flush())

    async def flush(self) -> None:
        requests, self.waiting = self.waiting, defaultdict(list)
        try:
            rows = await self.db.transaction(lambda s: orders.by_ids(s, list(requests)))
        except Exception as exc:
            logger.warning("tracking_read_failed", error=type(exc).__name__)
            rows = {}
        for uid, waiters in requests.items():
            for waiter in waiters:
                if not waiter.done():
                    waiter.set_result(rows.get(uid))
