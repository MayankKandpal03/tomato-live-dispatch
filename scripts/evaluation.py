"""Inspect the grading environment. Only --reset removes synthetic data."""

import argparse
import asyncio
import os
from statistics import median
from time import perf_counter

from redis.asyncio import Redis
from sqlalchemy import delete, select, text

from app.core.config import Settings
from app.core.db import Database
from app.core.redis import redis_client
from app.modules.auth.models import EVALUATION, Restaurant, Rider, Role, User
from app.modules.dispatch import queue
from app.modules.dispatch.models import Offer
from app.modules.memberships.models import Activation, Membership
from app.modules.orders.models import Order, OrderEvent, OrderKey
from app.modules.payments.models import Refund, WebhookEvent
from app.modules.restaurants.models import Dish
from app.modules.reviews.models import Review
from app.modules.riders.location_store import FREED, GEO, SEEN
from app.modules.support.models import DelayReport


async def evaluation(db: Database, redis: Redis, *, reset: bool) -> dict[str, int]:
    # ADDED: Only the evaluation hook creates passwordless actors with this marker.
    async with db.sessions.begin() as session:
        users = list(
            await session.scalars(
                select(User.id).where(
                    User.sandbox_id == EVALUATION,
                    User.role != Role.ADMIN,
                    User.email.is_(None),
                    User.password_hash.is_(None),
                )
            )
        )
        orders = list(
            await session.scalars(
                select(Order.id).where(Order.sandbox_id == EVALUATION, Order.customer_id.in_(users))
            )
        )
        targets = {str(uid).encode() for uid in orders}
        messages: list[bytes | str] = []
        for mid, fields in await redis.xrange(queue.STREAM) or []:
            if mid and fields and fields.get(b"order_id", b"") in targets:
                messages.append(mid)
        counts = {"actors": len(users), "orders": len(orders), "stream_entries": len(messages)}
        if not reset or not users:
            return counts

        payments = select(WebhookEvent.event_id).where(WebhookEvent.order_id.in_(orders))
        await session.execute(delete(Refund).where(Refund.event_id.in_(payments)))
        for model in (Review, DelayReport, OrderEvent, Offer, WebhookEvent, OrderKey):
            await session.execute(delete(model).where(model.order_id.in_(orders)))
        await session.execute(delete(Order).where(Order.id.in_(orders)))
        await session.execute(delete(OrderKey).where(OrderKey.user_id.in_(users)))
        for term in (Membership, Activation):
            await session.execute(delete(term).where(term.customer_id.in_(users)))
        await session.execute(delete(Dish).where(Dish.restaurant_id.in_(users)))
        for profile in (Rider, Restaurant, User):
            await session.execute(delete(profile).where(profile.id.in_(users)))

        # A shared Redis database can contain unrelated jobs and real rider locations.
        ids = [str(uid) for uid in users]
        async with redis.pipeline() as pipe:
            pipe.zrem(GEO, *ids)
            pipe.zrem(SEEN, *ids)
            pipe.srem(FREED, *ids)
            for uid in ids:
                pipe.delete(f"rider:{uid}:loc", f"surge:{uid}")
            for oid in orders:
                pipe.delete(f"delivery:{oid}", f"delivery:{oid}:attempts")
            if messages:
                pipe.xack(queue.STREAM, queue.GROUP, *messages)
                pipe.xdel(queue.STREAM, *messages)
            await pipe.execute()
    return counts


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reset", action="store_true", help="Remove evaluation actors and orders")
    args = parser.parse_args()
    settings = Settings()
    if not settings.eval_enabled:
        raise SystemExit("This command requires EVAL_ENABLED=true on the grading service")
    db = Database(settings)
    try:
        async with redis_client(settings) as redis:
            # Time warm connections from the service, excluding the browser and connection setup.
            async with db.engine.connect() as connection:
                sql, pings = [], []
                for _ in range(6):
                    start = perf_counter()
                    await connection.execute(text("SELECT 1"))
                    sql.append(1000 * (perf_counter() - start))
                    start = perf_counter()
                    await redis.ping()
                    pings.append(1000 * (perf_counter() - start))
                print("Region", os.getenv("RAILWAY_REPLICA_REGION", "unknown"))
                print(
                    "Median ms",
                    {"postgres": round(median(sql[1:]), 2), "redis": round(median(pings[1:]), 2)},
                )
            counts = await evaluation(db, redis, reset=args.reset)
            print("Removed" if args.reset else "Preview", counts)
    finally:
        await db.engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
