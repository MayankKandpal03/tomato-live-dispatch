# ADDED: Offer state and load counters change together under the same order lock.
from datetime import datetime
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.core.config import Settings
from app.core.db import Database
from app.core.errors import AppError
from app.modules.auth.models import Rider
from app.modules.auth.schemas import Actor
from app.modules.dispatch import repository
from app.modules.dispatch.models import Offer, OfferStatus
from app.modules.dispatch.routing import comparison, route
from app.modules.orders import repository as orders
from app.modules.orders.models import Order, PaymentStatus, Status
from app.modules.riders.location_store import fresh_point


def available(order: Order) -> bool:
    return (
        order.status == Status.READY
        and order.rider_id is None
        and order.payment_status == PaymentStatus.PAID
    )


async def release(
    db: AsyncSession, order: Order, offer: Offer, rider: Rider, status: OfferStatus, now: datetime
) -> None:
    rider.reserved_slots -= 1
    rider.load_g -= order.load_g
    offer.status = status
    offer.responded_at = now
    order.next_dispatch_at = now if status != OfferStatus.CANCELLED else None
    await orders.record(
        db, order, "OFFER_" + status.value, now, rider_id=str(rider.id), offer_id=str(offer.id)
    )


async def release_for_terminal(db: AsyncSession, order: Order, now: datetime) -> None:
    if order.rider_id:
        rider = await repository.locked_rider(db, order.rider_id)
        rider.active_orders -= 1
        rider.load_g -= order.load_g
    elif offer := await repository.pending(db, order.id):
        rider = await repository.locked_rider(db, offer.rider_id)
        await release(db, order, offer, rider, OfferStatus.CANCELLED, now)


async def respond(
    db: Database,
    uid: UUID,
    action: OfferStatus,
    actor: Actor | None = None,
    order_id: UUID | None = None,
    settings: Settings | None = None,
    redis: Redis | None = None,
    clock: Clock | None = None,
) -> tuple[UUID, int | None]:
    # Rank alternatives outside the lock. Verify the final position under the lock.
    sample = proposed = None
    if order_id is None and actor:
        identity = await db.transaction(lambda s: repository.owner(s, uid, actor.id))
        if not identity:
            raise AppError("NOT_FOUND", 404, "Offer not found")
        snapshot, initial = identity
        order_id = snapshot.id
        if action == OfferStatus.ACCEPTED and initial.status == OfferStatus.PENDING:
            proposed = initial.partner_id
            if proposed and settings and settings.batching_enabled and redis and clock:
                sample = await comparison(db, redis, snapshot, initial, clock.now(), settings)
    if order_id is None:
        raise AppError("NOT_FOUND", 404, "Offer not found")

    async def work(session: AsyncSession) -> tuple[UUID, int | None, OfferStatus]:
        target = order_id
        order: Order | None
        partner = None
        if proposed:
            order, partner = await repository.lock_pair(session, target, proposed)
        else:
            order = await orders.get(session, target, lock=True)
        if order is None:
            raise AppError("NOT_FOUND", 404, "Order not found")
        if action == OfferStatus.REPLACED and actor:
            offer = await repository.pending(session, target)
            if not offer:
                raise AppError("OFFER_NOT_PENDING", 409, "No pending offer")
        else:
            offer = await repository.locked_offer(session, uid)
        if offer.status != OfferStatus.PENDING:
            if actor is None or action == offer.status == OfferStatus.ACCEPTED:
                return target, None, offer.status
            if offer.status == OfferStatus.EXPIRED:
                raise AppError("OFFER_EXPIRED", 409, "Offer expired")
            if offer.status == OfferStatus.CANCELLED:
                raise AppError("ORDER_UNAVAILABLE", 409, "Order unavailable")
            raise AppError("OFFER_NOT_PENDING", 409, "Offer no longer pending")
        rider = await repository.locked_rider(session, offer.rider_id)
        if not available(order):
            # FIXED: Retire pre-READY reservations left by a previous worker version.
            await release(
                session,
                order,
                offer,
                rider,
                OfferStatus.CANCELLED,
                await repository.wall_time(session),
            )
            return target, None, OfferStatus.CANCELLED
        # FIXED: An offline sweep can race a new ping, cancellation or acceptance.
        result = action
        point = None
        if action == OfferStatus.ACCEPTED or (action == OfferStatus.REPLACED and not actor):
            if not redis or not clock or not settings:
                raise AppError("SERVICE_UNAVAILABLE", 503, "Presence check unavailable")
            point = await fresh_point(redis, rider.id, clock, settings.rider_offline_seconds)
            if not point:
                result = OfferStatus.REPLACED
            elif action == OfferStatus.REPLACED:
                return target, None, offer.status
        if action == OfferStatus.ACCEPTED and (
            not rider.is_active
            or rider.active_orders >= min(2, rider.capacity)
            or rider.load_g > rider.max_load_g
            or rider.sandbox_id != order.sandbox_id
        ):
            result = OfferStatus.REPLACED
        now = await repository.wall_time(session)
        if now >= offer.expires_at:
            result = OfferStatus.EXPIRED
        elif action == OfferStatus.EXPIRED:
            return target, None, offer.status
        if result != OfferStatus.ACCEPTED:
            await release(session, order, offer, rider, result, now)
            return target, order.dispatch_attempts, result
        batch: dict[str, str] = {}
        if partner:
            plan = None
            if (
                sample
                and point == sample.point
                and settings
                and partner.rider_id == rider.id
                and rider.is_active
                and rider.active_orders + rider.reserved_slots <= rider.capacity
            ):
                plan = route(partner, order, sample.point, settings)
            if plan is None:
                await release(session, order, offer, rider, OfferStatus.REPLACED, now)
                return target, order.dispatch_attempts, OfferStatus.REPLACED
            else:
                last, first = plan
                batch["first_pickup"] = str(first)
                partner.batched_with = order.id
                order.batched_with = partner.id
                partner.batch_last = last
                order.batch_last = not last
                partner.version += 1
                partner.updated_at = now
                await orders.record(session, partner, "BATCHED", now, None, **batch)
        rider.reserved_slots -= 1
        rider.active_orders += 1
        offer.status = result
        offer.responded_at = now
        order.rider_id = rider.id
        order.assigned_at = order.updated_at = now
        order.version += 1
        order.next_dispatch_at = None
        await orders.record(
            session,
            order,
            "ASSIGNED",
            now,
            actor,
            rider_id=str(rider.id),
            offer_id=str(offer.id),
            seconds=(now - offer.created_at).total_seconds(),
            **batch,
        )
        return target, None, result

    target, attempt, result = await db.transaction(work)
    # Commit the expired reservation before returning the conflict.
    if result == OfferStatus.CANCELLED and actor is not None:
        raise AppError("ORDER_UNAVAILABLE", 409, "Order unavailable")
    if result == OfferStatus.EXPIRED and actor is not None:
        raise AppError("OFFER_EXPIRED", 409, "Offer expired")
    if result == OfferStatus.REPLACED and action == OfferStatus.ACCEPTED:
        raise AppError("ORDER_UNAVAILABLE", 409, "Route changed. A new offer will be sent.")
    return target, attempt
