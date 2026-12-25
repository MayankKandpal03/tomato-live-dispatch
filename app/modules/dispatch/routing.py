# ADDED: Surge changes the search radius. Batch preferences never change capacity.
import json
from collections import Counter
from datetime import datetime
from functools import partial
from uuid import UUID

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import Settings
from app.core.db import Database
from app.core.geo import distance_m
from app.modules.auth.schemas import Point
from app.modules.dispatch import repository
from app.modules.orders.models import Order, Status
from app.modules.riders.location_store import nearby, position
from app.modules.riders.schemas import Nearby, Position


def pickup(order: Order) -> Point:
    return Point(lat=order.pickup_lat, lng=order.pickup_lng)


def drop(order: Order) -> Point:
    return Point(lat=order.drop_lat, lng=order.drop_lng)


def route(
    first: Order, second: Order, rider: Point, settings: Settings
) -> tuple[bool, UUID] | None:
    # True means the existing customer receives the second drop.
    if first.status != Status.READY or first.batched_with or first.id == second.id:
        return None
    a, b = pickup(first), pickup(second)
    x, y = drop(first), drop(second)
    pickups = distance_m(a, b)
    drops = distance_m(x, y)
    if pickups > 300 or drops > 1500:
        return None
    first_leg, last_pickup = (a, b) if distance_m(rider, a) <= distance_m(rider, b) else (b, a)
    last = distance_m(last_pickup, x) > distance_m(last_pickup, y)
    path = distance_m(rider, first_leg) + pickups + distance_m(last_pickup, y if last else x)
    path += drops if last else 0
    extra = path - distance_m(rider, a) - distance_m(a, x)
    seconds = (
        extra * settings.road_factor * 3.6 / settings.speed_kmph + settings.pickup_wait_seconds
    )
    if seconds + (settings.handover_seconds if last else 0) > 360:
        return None
    return last, first.id if first_leg is a else second.id


# FIXED: Compare against eligible riders, including candidates beyond the first page.
async def ranked(
    db: Database,
    redis: Redis,
    order: Order,
    now: datetime,
    settings: Settings,
    radius: float,
    limit: int = 50,
) -> tuple[list[Nearby], bool]:
    while True:
        hits = await nearby(
            redis, pickup(order), radius, limit + 1, now, settings.rider_offline_seconds
        )
        if len(hits) <= limit or hits[-1].metres != hits[-2].metres:
            break
        limit *= 2
    page = hits[:limit]
    if not page:
        return [], False
    loads = await db.transaction(
        lambda s: repository.eligible(
            s, order.id, [h.rider_id for h in page], settings.reoffer_cooldown_seconds
        )
    )
    ordered = sorted(
        (h for h in page if h.rider_id in loads),
        key=lambda h: (h.metres, loads[h.rider_id][0], h.rider_id),
    )
    return ordered, len(hits) > limit


async def comparison(
    db: Database, redis: Redis, order: Order, rider: UUID, now: datetime, settings: Settings
) -> Position | None:
    try:
        sample = await position(redis, rider, now, settings.rider_offline_seconds)
        if not sample or not sample.seen_at:
            return None
        metres = distance_m(sample.point, pickup(order))
        radius = settings.dispatch_radius_km * 1000
        if metres > radius and settings.surge_enabled:
            if await zone(db, redis, order, now, settings) == "surge":
                radius = max(radius, 8000)
        if metres > radius:
            return None
        # The pending offer already occupies the proposed rider's slot.
        limit = 50
        while True:
            candidates, more = await ranked(db, redis, order, now, settings, radius, limit)
            if candidates:
                return (
                    sample if metres <= candidates[0].metres + settings.batch_max_extra_m else None
                )
            if not more:
                return sample
            limit *= 2
    except RedisError:
        return None


async def prefer(
    db: Database, redis: Redis, order: Order, hits: list[Nearby], now: datetime, settings: Settings
) -> UUID | None:
    ids = [
        hit.rider_id for hit in hits if hit.metres <= hits[0].metres + settings.batch_max_extra_m
    ]
    orders = await db.transaction(lambda s: repository.partners(s, ids))
    for i, hit in enumerate(hits):
        if hit.rider_id not in orders:
            continue
        partner = orders[hit.rider_id]
        sample = await position(redis, hit.rider_id, now, settings.rider_offline_seconds)
        if sample and sample.seen_at and route(partner, order, sample.point, settings) is not None:
            hits.insert(0, hits.pop(i))
            return partner.id
    return None


async def zone(db: Database, redis: Redis, order: Order, now: datetime, settings: Settings) -> str:
    hits = await nearby(
        redis,
        pickup(order),
        settings.dispatch_radius_km * 1000,
        5000,
        now,
        settings.rider_offline_seconds,
    )
    demand, slots = await db.transaction(
        lambda s: repository.pressure(
            s, pickup(order), settings.dispatch_radius_km * 1000, [h.rider_id for h in hits]
        )
    )
    ratio = demand / max(slots, 1)
    level = "surge" if ratio >= 1.5 else "busy" if ratio >= 0.8 else "normal"
    data = {
        "restaurant_id": str(order.restaurant_id),
        "level": level,
        "checked_at": now.isoformat(),
        "waiting": demand,
        "free_slots": slots,
        "ratio": round(ratio, 2),
    }
    await redis.set(f"surge:{order.restaurant_id}", json.dumps(data), ex=60)
    return level


async def zones(redis: Redis) -> list[dict[str, object]]:
    keys = [key async for key in redis.scan_iter(match="surge:*")]
    return [json.loads(value) for value in await redis.mget(keys) if value] if keys else []


# FIXED: Preserve each match's zone until the whole window has been offered.
type Proposal = tuple[Nearby | None, str]


async def match_window(
    db: Database, redis: Redis, settings: Settings, now: datetime, orders: list[Order]
) -> dict[UUID, Proposal]:
    pairs = []
    for order in orders:
        if not order.ready_at:
            continue
        level = await zone(db, redis, order, now, settings)
        radius = settings.dispatch_radius_km * 1000
        if level == "surge":
            radius = max(radius, 8000)
        hits = await nearby(redis, pickup(order), radius, 5000, now, settings.rider_offline_seconds)
        loads = await db.transaction(
            partial(
                repository.eligible,
                uid=order.id,
                riders=[h.rider_id for h in hits],
                cooldown=settings.reoffer_cooldown_seconds,
            )
        )
        band = -int((now - order.ready_at).total_seconds() // 2)
        for h in hits:
            if h.rider_id in loads:
                load, slots = loads[h.rider_id]
                pairs.append((band, h.metres, load, h.rider_id, order.id, slots, (h, level)))
    used: Counter[UUID] = Counter()
    selected: dict[UUID, Proposal] = {}
    for _, _, _, rider, uid, slots, proposal in sorted(pairs):
        if uid not in selected and used[rider] < slots:
            selected[uid] = proposal
            used[rider] += 1
    # Commit proposals in greedy order. The matcher rechecks actual slots after every write.
    return selected
