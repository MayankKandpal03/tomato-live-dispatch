# ADDED: All dispatch writers lock the order before the offer and rider.
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.geo import distance_m
from app.modules.auth.models import Rider
from app.modules.auth.schemas import Point
from app.modules.dispatch.models import Offer, OfferStatus
from app.modules.dispatch.schemas import OfferDetails, OfferView, Pending
from app.modules.orders.models import Order, OrderEvent, PaymentStatus, Status

# ADDED: Allow the immediate stream message to run before recovering a lost wake-up.
RECOVERY_DELAY = timedelta(seconds=5)


async def wall_time(db: AsyncSession) -> datetime:
    now: datetime = (await db.execute(select(func.clock_timestamp()))).scalar_one()
    return now


async def pending(db: AsyncSession, uid: UUID) -> Offer | None:
    return await db.scalar(
        select(Offer)
        .where(Offer.order_id == uid, Offer.status == OfferStatus.PENDING)
        .with_for_update()
    )


async def listing(db: AsyncSession, rider: UUID) -> Pending:
    rows = await db.execute(
        select(Offer.id, Offer.order_id)
        .where(
            Offer.rider_id == rider,
            Offer.status == OfferStatus.PENDING,
            Offer.expires_at > func.clock_timestamp(),
        )
        .order_by(Offer.expires_at)
    )
    return Pending(offers=[OfferView(offer_id=row.id, order_id=row.order_id) for row in rows])


# FIXED: Read the immutable offer identity and proposed route in one authorized query.
async def owner(db: AsyncSession, uid: UUID, rider: UUID) -> tuple[Order, Offer] | None:
    row = (
        await db.execute(
            select(Order, Offer)
            .join(Offer, Offer.order_id == Order.id)
            .where(Offer.id == uid, Offer.rider_id == rider)
        )
    ).one_or_none()
    return (row[0], row[1]) if row else None


async def details(db: AsyncSession, rider: UUID) -> list[OfferDetails]:
    rows = await db.execute(
        select(Order, Offer)
        .join(Offer, Offer.order_id == Order.id)
        .where(
            Offer.rider_id == rider,
            Offer.status == OfferStatus.PENDING,
            Offer.expires_at > func.clock_timestamp(),
        )
        .order_by(Offer.expires_at)
    )
    return [
        OfferDetails(
            order_id=o.id,
            offer_id=f.id,
            expires_at=f.expires_at,
            load_g=o.load_g,
            distance_m=o.distance_m,
            pickup=Point(lat=o.pickup_lat, lng=o.pickup_lng),
            drop=Point(lat=o.drop_lat, lng=o.drop_lng),
        )
        for o, f in rows
    ]


async def offered_radius(db: AsyncSession, offer: Offer, normal: float) -> float:
    data = await db.scalar(
        select(OrderEvent.data).where(
            OrderEvent.order_id == offer.order_id,
            OrderEvent.type == "OFFER_CREATED",
            OrderEvent.data["offer_id"].as_string() == str(offer.id),
        )
    )
    if data and "radius_m" in data:
        return float(data["radius_m"])
    # Offers created before the upgrade recorded only the zone.
    return max(normal, 8000) if data and data.get("zone") == "surge" else normal


# ADDED: Query only reservations, including ones missed after an interrupted sign-off.
async def reservations(db: AsyncSession, rider: UUID | None) -> list[tuple[UUID, UUID, UUID]]:
    query = select(Offer.order_id, Offer.id, Offer.rider_id).where(
        Offer.status == OfferStatus.PENDING
    )
    if rider is not None:
        query = query.where(Offer.rider_id == rider)
    return [(order, offer, owner) for order, offer, owner in await db.execute(query)]


async def expired(db: AsyncSession) -> list[tuple[UUID, UUID]]:
    rows = await db.execute(
        select(Offer.order_id, Offer.id)
        .where(Offer.status == OfferStatus.PENDING, Offer.expires_at <= func.now())
        .order_by(Offer.expires_at)
        .limit(200)
    )
    return [(order_id, offer_id) for order_id, offer_id in rows]


async def claim(db: AsyncSession, now: datetime) -> list[tuple[UUID, int]]:
    exists = (
        select(Offer.id)
        .where(Offer.order_id == Order.id, Offer.status == OfferStatus.PENDING)
        .exists()
    )
    orders = await db.scalars(
        select(Order)
        .where(
            Order.status == Status.READY,
            Order.payment_status == PaymentStatus.PAID,
            Order.rider_id.is_(None),
            Order.next_dispatch_at <= now,
            ~exists,
        )
        .order_by(Order.dispatch_attempts > 0, Order.next_dispatch_at, Order.id)
        .limit(200)
        .with_for_update(skip_locked=True)
    )
    tasks = []
    for order in orders:
        order.next_dispatch_at = now + RECOVERY_DELAY
        tasks.append((order.id, order.dispatch_attempts))
    return tasks


load = Rider.active_orders + Rider.reserved_slots


# ADDED: One worker batch can contain a whole fleet coming online together.
async def wake(db: AsyncSession, now: datetime, points: dict[UUID, Point], radius: float) -> None:
    riders = list(
        await db.scalars(
            select(Rider).where(Rider.id.in_(points.keys()), Rider.is_active, load < Rider.capacity)
        )
    )
    if not riders:
        return
    # shortcut: page past 300 if timed retries start delaying older neighbourhoods.
    waiting = await db.scalars(
        select(Order)
        .where(
            Order.status == Status.READY,
            Order.payment_status == PaymentStatus.PAID,
            Order.rider_id.is_(None),
            Order.dispatch_attempts > 0,
            Order.next_dispatch_at > now,
        )
        .order_by(Order.ready_at, Order.id)
        .limit(300)
        .with_for_update(skip_locked=True)
    )
    # One free rider must not cause the whole queue to retry at once.
    budget = dict.fromkeys(points, 5)
    for order in waiting:
        pickup = Point(lat=order.pickup_lat, lng=order.pickup_lng)
        for rider in riders:
            if (
                budget[rider.id]
                and rider.sandbox_id == order.sandbox_id
                and rider.load_g + order.load_g <= rider.max_load_g
                and distance_m(points[rider.id], pickup) <= radius
            ):
                order.next_dispatch_at = now
                budget[rider.id] -= 1
                break


async def eligible(
    db: AsyncSession,
    uid: UUID,
    riders: list[UUID],
    cooldown: int,
    grams: int,
    sandbox_id: UUID | None,
) -> dict[UUID, tuple[int, int]]:
    recent = select(Offer.rider_id).where(
        Offer.order_id == uid, Offer.responded_at > func.now() - timedelta(seconds=cooldown)
    )
    rows = await db.execute(
        select(Rider.id, load, Rider.capacity - load).where(
            Rider.id.in_(riders),
            Rider.is_active,
            load < Rider.capacity,
            Rider.load_g + grams <= Rider.max_load_g,
            Rider.sandbox_id == sandbox_id,
            Rider.id.not_in(recent),
        )
    )
    return {rider_id: (count, free) for rider_id, count, free in rows}


async def reserve(db: AsyncSession, rider: UUID, order: Order) -> bool:
    row = await db.scalar(
        update(Rider)
        .where(
            Rider.id == rider,
            Rider.is_active,
            load < Rider.capacity,
            Rider.load_g + order.load_g <= Rider.max_load_g,
            Rider.sandbox_id == order.sandbox_id,
        )
        .values(reserved_slots=Rider.reserved_slots + 1, load_g=Rider.load_g + order.load_g)
        .returning(Rider.id)
    )
    return row is not None


async def locked_rider(db: AsyncSession, rider: UUID) -> Rider:
    return (await db.execute(select(Rider).where(Rider.id == rider).with_for_update())).scalar_one()


async def locked_offer(db: AsyncSession, uid: UUID) -> Offer:
    return (await db.execute(select(Offer).where(Offer.id == uid).with_for_update())).scalar_one()


# ADDED: Read load and proposed pairing before the final order, offer and rider locks.
async def pressure(
    db: AsyncSession, origin: Point, radius: float, riders: list[UUID], sandbox_id: UUID | None
) -> tuple[int, int]:
    # FIXED: Count distinct pickup points in the same circle as rider supply.
    rows = await db.execute(
        select(Order.pickup_lat, Order.pickup_lng, func.count())
        .where(
            Order.status == Status.READY,
            Order.rider_id.is_(None),
            Order.next_dispatch_at.is_not(None),
            Order.payment_status == PaymentStatus.PAID,
            Order.sandbox_id == sandbox_id,
            func.abs(Order.pickup_lat - origin.lat) <= radius / 110000,
        )
        .group_by(Order.pickup_lat, Order.pickup_lng)
    )
    waiting = sum(
        n for lat, lng, n in rows if distance_m(origin, Point(lat=lat, lng=lng)) <= radius
    )
    if not riders:
        return waiting, 0
    slots = await db.scalar(
        select(func.sum(Rider.capacity - load)).where(
            Rider.id.in_(riders), Rider.is_active, Rider.sandbox_id == sandbox_id
        )
    )
    return waiting or 0, slots or 0


async def partners(db: AsyncSession, riders: list[UUID]) -> dict[UUID, Order]:
    rows = await db.scalars(
        select(Order)
        .where(
            Order.status == Status.READY,
            Order.rider_id.in_(riders),
            Order.batched_with.is_(None),
        )
        .order_by(Order.assigned_at.desc())
    )
    return {o.rider_id: o for o in rows if o.rider_id}


async def lock_pair(db: AsyncSession, uid: UUID, partner: UUID) -> tuple[Order, Order]:
    rows = await db.scalars(
        select(Order)
        .where(Order.id.in_([uid, partner]))
        .order_by(Order.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    orders = {o.id: o for o in rows}
    return orders[uid], orders[partner]
