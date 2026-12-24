# ADDED: GEO and ranking run outside the transaction that acquires the slot.
from datetime import timedelta
from functools import partial
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.core.config import Settings
from app.core.db import Database
from app.modules.auth.schemas import Point
from app.modules.dispatch import repository, routing
from app.modules.dispatch.models import Offer, OfferStatus
from app.modules.dispatch.service import available
from app.modules.orders import repository as orders
from app.modules.riders.location_store import nearby
from app.modules.riders.schemas import Nearby


async def dispatch(
    db: Database, redis: Redis, clock: Clock, settings: Settings, uid: UUID, attempt: int
) -> None:
    snapshot = await db.transaction(lambda s: orders.get(s, uid))
    if not snapshot or not available(snapshot) or snapshot.dispatch_attempts != attempt:
        return

    level = (
        await routing.zone(db, redis, snapshot, clock.now(), settings)
        if settings.surge_enabled
        else "normal"
    )
    radius = settings.dispatch_radius_km * 1000
    if level == "surge":
        radius = max(radius, 8000)

    async def try_offer(
        session: AsyncSession, hit: Nearby | None, partner: UUID | None = None
    ) -> bool:
        order = await orders.get(session, uid, lock=True)
        if not order or not available(order) or order.dispatch_attempts != attempt:
            return True
        if await repository.pending(session, uid):
            return True
        if hit is None:
            delay = min(2 ** min(attempt + 1, 4), 15)
            order.next_dispatch_at = clock.now() + timedelta(seconds=delay)
            order.dispatch_attempts += 1
            await orders.record(session, order, "NO_RIDER_AVAILABLE", clock.now(), attempt=attempt)
            return True
        if not await repository.reserve(session, hit.rider_id):
            return False
        now = await repository.wall_time(session)
        order.dispatch_attempts += 1
        order.next_dispatch_at = None
        offer = Offer(
            order_id=uid,
            rider_id=hit.rider_id,
            status=OfferStatus.PENDING,
            partner_id=partner,
            attempt=order.dispatch_attempts,
            distance_m=hit.metres,
            created_at=now,
            expires_at=now + timedelta(seconds=settings.offer_timeout_seconds),
        )
        session.add(offer)
        await session.flush()
        await orders.record(
            session,
            order,
            "OFFER_CREATED",
            now,
            rider_id=str(hit.rider_id),
            offer_id=str(offer.id),
            expires_at=offer.expires_at.isoformat(),
            zone=level,
        )
        return True

    origin = Point(lat=snapshot.pickup_lat, lng=snapshot.pickup_lng)
    limit = 50
    while True:
        hits = await nearby(
            redis,
            origin,
            radius,
            limit + 1,
            clock.now(),
            settings.rider_offline_seconds,
        )
        if len(hits) > limit and hits[-1].metres == hits[-2].metres:
            limit *= 2
            continue
        candidates = hits[:limit]
        if candidates:
            loads = await db.transaction(
                partial(
                    repository.eligible,
                    uid=uid,
                    riders=[h.rider_id for h in candidates],
                    cooldown=settings.reoffer_cooldown_seconds,
                )
            )
            ranked = sorted(
                (h for h in candidates if h.rider_id in loads),
                key=lambda h: (h.metres, loads[h.rider_id], h.rider_id),
            )
            partner = None
            if settings.batching_enabled and ranked:
                partner = await routing.prefer(db, redis, snapshot, ranked, clock.now(), settings)
            for i, hit in enumerate(ranked):
                if await db.transaction(
                    partial(try_offer, hit=hit, partner=partner if i == 0 else None)
                ):
                    return
        if len(hits) <= limit:
            break
        limit *= 2
    await db.transaction(lambda s: try_offer(s, None))
