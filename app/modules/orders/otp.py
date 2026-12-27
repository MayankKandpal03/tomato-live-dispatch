"""Delivery codes stay outside order responses, history, logs and tracking broadcasts."""

import secrets
from datetime import datetime
from uuid import UUID

from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import Database
from app.core.errors import AppError
from app.core.geo import distance_m
from app.modules.auth.models import Role
from app.modules.auth.schemas import Actor, Point
from app.modules.orders.models import Order, Status
from app.modules.riders.location_store import positions
from app.modules.riders.schemas import Position

TTL = 600


async def destinations(db: AsyncSession) -> dict[UUID, tuple[UUID, Point]]:
    rows = await db.execute(
        select(Order.id, Order.rider_id, Order.drop_lat, Order.drop_lng).where(
            Order.status == Status.PICKED_UP, Order.rider_id.is_not(None)
        )
    )
    return {uid: (rider, Point(lat=lat, lng=lng)) for uid, rider, lat, lng in rows if rider}


def nearby(sample: Position, drop: Point, now: datetime) -> bool:
    return sample.fresh(now, 30) and distance_m(sample.point, drop) <= 1000


async def issue(redis: Redis, now: datetime, stops: dict[UUID, tuple[UUID, Point]]) -> None:
    samples = await positions(redis, {rider for rider, _ in stops.values()}, now, 30)
    if not samples:
        return
    async with redis.pipeline(transaction=False) as pipe:
        for uid, (rider, drop) in stops.items():
            pos = samples.get(rider)
            if pos and nearby(pos, drop, now):
                pipe.set(f"delivery:{uid}", f"{secrets.randbelow(1000000):06}", ex=TTL, nx=True)
        await pipe.execute()


async def scan(db: Database, redis: Redis, now: datetime) -> None:
    await issue(redis, now, await db.transaction(destinations))


async def customer_code(redis: Redis, order: Order, now: datetime) -> dict[str, str | int | None]:
    if order.status != Status.PICKED_UP or not order.rider_id:
        return {"otp": None, "expires_in": 0}
    key = f"delivery:{order.id}"
    # Cover the interval between pickup or a location update and the next worker tick.
    await issue(
        redis, now, {order.id: (order.rider_id, Point(lat=order.drop_lat, lng=order.drop_lng))}
    )
    async with redis.pipeline() as pipe:
        pipe.get(key)
        pipe.ttl(key)
        code, ttl = await pipe.execute()
    return {"otp": code.decode() if code else None, "expires_in": max(ttl, 0)}


async def verify(redis: Redis, order: Order, actor: Actor, code: str | None) -> None:
    if actor.role != Role.RIDER or order.rider_id != actor.id:
        raise AppError("FORBIDDEN", 403, "Only the assigned rider can verify delivery")
    if not code:
        raise AppError("OTP_REQUIRED", 409, "Ask the customer for their delivery code")
    key = f"delivery:{order.id}"
    try:
        async with redis.pipeline() as pipe:
            pipe.get(key)
            pipe.incr(key + ":attempts")
            pipe.expire(key + ":attempts", TTL, nx=True)
            expected, count, _ = await pipe.execute()
    except RedisError as exc:
        raise AppError("SERVICE_UNAVAILABLE", 503, "Delivery verification unavailable") from exc
    if count > 5:
        raise AppError("OTP_LOCKED", 429, "Too many attempts. Wait for a new delivery code.")
    if not expected or not secrets.compare_digest(expected, code.encode()):
        raise AppError("INVALID_OTP", 409, "Invalid or expired code. Check with the customer.")
