# ADDED: GEO and ranking run outside the transaction that acquires the slot.
from datetime import timedelta
from functools import partial
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.core.config import Settings
from app.core.db import Database
from app.modules.dispatch import repository, routing
from app.modules.dispatch.models import Offer, OfferStatus
from app.modules.dispatch.service import available
from app.modules.orders import repository as orders
from app.modules.orders.models import Order
from app.modules.riders.location_store import fresh_point
from app.modules.riders.schemas import Nearby


async def dispatch(
    db: Database,
    redis: Redis,
    clock: Clock,
    settings: Settings,
    uid: UUID,
    attempt: int,
    proposal: routing.Proposal | None = None,
    snapshots: dict[UUID, Order] | None = None,
) -> None:
    # FIXED: Share the batch read. The reservation still reloads under the order lock.
    snapshot = (
        snapshots.get(uid)
        if snapshots is not None
        else await db.transaction(lambda s: orders.get(s, uid))
    )
    if not snapshot or not available(snapshot) or snapshot.dispatch_attempts != attempt:
        return

    # FIXED: The first reservation changes demand for the next window, not this one.
    candidate, level = proposal or (None, "normal")
    if not proposal and settings.surge_enabled:
        level = await routing.zone(db, redis, snapshot, clock.now(), settings)
    radius = settings.dispatch_radius_km * 1000
    if level == "surge":
        radius = max(radius, 8000)

    class RiderMoved(Exception):
        pass

    async def try_offer(
        session: AsyncSession, hit: Nearby | None, partner: UUID | None = None
    ) -> bool:
        order = await orders.get(session, uid, lock=True)
        if not order or not available(order) or order.dispatch_attempts != attempt:
            return True
        if await repository.pending(session, uid):
            return True
        if hit is None:
            # FIXED: Quiet abandoned orders. A nearby free rider still wakes them early.
            delay = min(2 ** min(attempt + 1, 9), 300)
            order.next_dispatch_at = clock.now() + timedelta(seconds=delay)
            order.dispatch_attempts += 1
            if not await orders.shortage(session, uid):
                await orders.record(
                    session, order, "NO_RIDER_AVAILABLE", clock.now(), attempt=attempt
                )
            return True
        if not await repository.reserve(session, hit.rider_id, order):
            return False
        # FIXED: Re-rank if the candidate moved during either database lock wait.
        point = await fresh_point(redis, hit.rider_id, clock, settings.rider_offline_seconds)
        if point != hit.point:
            raise RiderMoved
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
            radius_m=radius,
            seconds=max(0, (now - order.ready_at).total_seconds()) if order.ready_at else 0,
        )
        return True

    # A lost window proposal falls back to the ordinary search and lock checks.
    limit = 50
    retries = 3
    while retries:
        if candidate and candidate.metres <= radius and not settings.batching_enabled:
            try:
                if await db.transaction(partial(try_offer, hit=candidate)):
                    return
            except RiderMoved:
                pass
        candidate = None
        ranked, more = await routing.ranked(
            db, redis, snapshot, clock.now(), settings, radius, limit
        )
        if ranked:
            partner = (
                await routing.partner_for(db, snapshot, ranked[0], settings)
                if settings.batching_enabled
                else None
            )
            try:
                for i, hit in enumerate(ranked):
                    if await db.transaction(
                        partial(try_offer, hit=hit, partner=partner if i == 0 else None)
                    ):
                        return
            except RiderMoved:
                retries -= 1
                continue
        if not more:
            break
        limit *= 2
    await db.transaction(lambda s: try_offer(s, None))
