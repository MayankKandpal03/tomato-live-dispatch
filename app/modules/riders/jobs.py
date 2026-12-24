# ADDED: Keep existing assignments when a rider goes silent.
from functools import partial

from redis.asyncio import Redis

from app.core.clock import Clock
from app.core.db import Database
from app.modules.orders import repository
from app.modules.riders import location_store


async def expire_riders(db: Database, redis: Redis, clock: Clock, offline_seconds: int) -> None:
    while expired := await location_store.sweep(redis, clock.now(), offline_seconds):
        orders = await db.transaction(partial(repository.active_for, riders=expired))
        for order in orders:
            if await redis.zscore(location_store.SEEN, str(order.rider_id)) is None:
                await db.transaction(
                    partial(repository.flag_offline, previous=order, now=clock.now())
                )
        if len(expired) < 200:
            break
