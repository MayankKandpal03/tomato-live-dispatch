# ADDED: Offer state and load counters change together under the same order lock.
from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.db import Database
from app.core.errors import AppError
from app.modules.auth.models import Rider
from app.modules.auth.schemas import Actor, Point
from app.modules.dispatch import repository
from app.modules.dispatch.models import Offer, OfferStatus
from app.modules.dispatch.routing import route
from app.modules.orders import repository as orders
from app.modules.orders.models import Order, PaymentStatus, Status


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
    elif order.status == Status.READY and (offer := await repository.pending(db, order.id)):
        rider = await repository.locked_rider(db, offer.rider_id)
        await release(db, order, offer, rider, OfferStatus.CANCELLED, now)


async def respond(
    db: Database,
    uid: UUID,
    action: OfferStatus,
    actor: Actor | None = None,
    order_id: UUID | None = None,
    settings: Settings | None = None,
    location: Point | None = None,
) -> tuple[UUID, int | None]:
    async def work(session: AsyncSession) -> tuple[UUID, int | None, OfferStatus]:
        target = order_id
        if target is None and actor:
            target = await repository.owner(session, uid, actor.id)
        if target is None:
            raise AppError("NOT_FOUND", 404, "Offer not found")
        proposed = (
            await repository.proposed(session, uid, actor.id)
            if actor and settings and settings.batching_enabled
            else None
        )
        order: Order | None
        partner = None
        if proposed:
            order, partner = await repository.lock_pair(session, target, proposed)
        else:
            order = await orders.get(session, target, lock=True)
        if order is None:
            raise AppError("NOT_FOUND", 404, "Order not found")
        if action == OfferStatus.REPLACED:
            offer = await repository.pending(session, target)
            if not offer:
                raise AppError("OFFER_NOT_PENDING", 409, "No pending offer")
        else:
            offer = await repository.locked_offer(session, uid)
        if offer.status != OfferStatus.PENDING:
            if action == OfferStatus.EXPIRED or action == offer.status == OfferStatus.ACCEPTED:
                return target, None, offer.status
            if offer.status == OfferStatus.EXPIRED:
                raise AppError("OFFER_EXPIRED", 409, "Offer expired")
            if offer.status == OfferStatus.CANCELLED:
                raise AppError("ORDER_UNAVAILABLE", 409, "Order unavailable")
            raise AppError("OFFER_NOT_PENDING", 409, "Offer no longer pending")
        if not available(order):
            raise AppError("ORDER_UNAVAILABLE", 409, "Order unavailable")
        rider = await repository.locked_rider(session, offer.rider_id)
        now = await repository.wall_time(session)
        if now >= offer.expires_at:
            result = OfferStatus.EXPIRED
        elif action == OfferStatus.EXPIRED:
            return target, None, offer.status
        else:
            result = action
        if result != OfferStatus.ACCEPTED:
            await release(session, order, offer, rider, result, now)
            return target, order.dispatch_attempts, result
        if partner and settings:
            last = (
                route(partner, order, location, settings)
                if location and partner.rider_id == rider.id
                else None
            )
            if last is None:
                await release(session, order, offer, rider, OfferStatus.REPLACED, now)
                return target, order.dispatch_attempts, OfferStatus.REPLACED
            else:
                partner.batched_with = order.id
                order.batched_with = partner.id
                partner.batch_last = last
                order.batch_last = not last
                partner.version += 1
                partner.updated_at = now
                await orders.record(session, partner, "BATCHED", now)
        rider.reserved_slots -= 1
        rider.active_orders += 1
        offer.status = result
        offer.responded_at = now
        order.rider_id = rider.id
        order.assigned_at = order.updated_at = now
        order.version += 1
        order.next_dispatch_at = None
        await orders.record(
            session, order, "ASSIGNED", now, actor, rider_id=str(rider.id), offer_id=str(offer.id)
        )
        return target, None, result

    target, attempt, result = await db.transaction(work)
    # Commit the expired reservation before returning the conflict.
    if result == OfferStatus.EXPIRED and action != OfferStatus.EXPIRED:
        raise AppError("OFFER_EXPIRED", 409, "Offer expired")
    if result == OfferStatus.REPLACED and action == OfferStatus.ACCEPTED:
        raise AppError("ORDER_UNAVAILABLE", 409, "Route changed. A new offer will be sent.")
    return target, attempt
