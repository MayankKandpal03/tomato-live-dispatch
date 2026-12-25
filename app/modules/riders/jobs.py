# ADDED: Keep existing assignments when a rider goes silent.
from functools import partial
from uuid import UUID

from redis.asyncio import Redis

from app.core.clock import Clock
from app.core.config import Settings
from app.core.db import Database
from app.modules.dispatch import queue, service
from app.modules.dispatch import repository as offers
from app.modules.dispatch.models import OfferStatus
from app.modules.orders import repository
from app.modules.riders import location_store


async def reoffer_offline(
    db: Database, redis: Redis, clock: Clock, settings: Settings, rider: UUID | None = None
) -> None:
    rows = await db.transaction(lambda s: offers.reservations(s, rider))
    seconds = settings.rider_offline_seconds
    samples = await location_store.positions(
        redis, {uid for _, _, uid in rows}, clock.now(), seconds
    )
    for order, offer, owner in rows:
        if (sample := samples.get(owner)) and sample.fresh(clock.now(), seconds):
            continue
        # Lock the exact offer, never a successor issued by another worker.
        _, attempt = await service.respond(
            db,
            offer,
            OfferStatus.REPLACED,
            order_id=order,
            settings=settings,
            redis=redis,
            clock=clock,
        )
        if attempt is not None:
            await queue.enqueue(redis, order, attempt)


async def flag_assigned(db: Database, redis: Redis, clock: Clock, expired: list[UUID]) -> None:
    orders = await db.transaction(partial(repository.active_for, riders=expired))
    for order in orders:
        if await redis.zscore(location_store.SEEN, str(order.rider_id)) is None:
            await db.transaction(partial(repository.flag_offline, previous=order, now=clock.now()))


async def go_offline(
    db: Database, redis: Redis, clock: Clock, settings: Settings, uid: UUID
) -> None:
    changed = await location_store.disconnect(redis, uid)
    await reoffer_offline(db, redis, clock, settings, uid)
    if changed:
        await flag_assigned(db, redis, clock, [uid])


async def expire_riders(db: Database, redis: Redis, clock: Clock, offline_seconds: int) -> None:
    while expired := await location_store.sweep(redis, clock.now(), offline_seconds):
        await flag_assigned(db, redis, clock, expired)
        if len(expired) < 200:
            break
