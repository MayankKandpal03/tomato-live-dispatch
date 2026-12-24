# ADDED: Surge changes the search radius. Batch preferences never change capacity.
import json
from datetime import datetime
from uuid import UUID

from redis.asyncio import Redis

from app.core.config import Settings
from app.core.db import Database
from app.core.geo import distance_m
from app.modules.auth.schemas import Point
from app.modules.dispatch import repository
from app.modules.orders.models import Order, Status
from app.modules.riders.location_store import nearby, position
from app.modules.riders.schemas import Nearby


def pickup(order: Order) -> Point:
    return Point(lat=order.pickup_lat, lng=order.pickup_lng)


def drop(order: Order) -> Point:
    return Point(lat=order.drop_lat, lng=order.drop_lng)


def route(first: Order, second: Order, rider: Point, settings: Settings) -> bool | None:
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
    return last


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
        lambda s: repository.pressure(s, order.restaurant_id, [h.rider_id for h in hits])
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


# ADDED: Rank simultaneous jobs in two-second waiting bands before writer contention.
async def priority(
    db: Database, redis: Redis, settings: Settings, now: datetime, uid: UUID
) -> tuple[int, float, int, UUID]:
    from app.modules.orders.repository import get

    order = await db.transaction(lambda s: get(s, uid))
    if not order or not order.ready_at or order.rider_id:
        return (0, float("inf"), 0, uid)
    hits = await nearby(redis, pickup(order), 8000, 100, now, settings.rider_offline_seconds)
    loads = await db.transaction(
        lambda s: repository.eligible(
            s, uid, [h.rider_id for h in hits], settings.reoffer_cooldown_seconds
        )
    )
    distance, load = min(
        ((h.metres, loads[h.rider_id]) for h in hits if h.rider_id in loads),
        default=(float("inf"), 0),
    )
    return (-int((now - order.ready_at).total_seconds() // 2), distance, load, uid)
