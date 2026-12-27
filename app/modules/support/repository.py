# ADDED: Select active orders, bounded evidence and durable daily quota.
from datetime import date, datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import distinct_on, insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.dispatch.models import Offer, OfferStatus
from app.modules.orders.models import Order, OrderEvent, Status
from app.modules.support.models import DailyUsage, DelayReport

active = Order.status.not_in([Status.DELIVERED, Status.CANCELLED])


async def choices(db: AsyncSession, uid: UUID) -> list[UUID]:
    return list(
        await db.scalars(
            select(Order.id)
            .where(active, Order.customer_id == uid)
            .order_by(Order.created_at.desc(), Order.id.desc())
            .limit(100)
        )
    )


# ADDED: With nothing active, the question is about the most recent order.
async def latest(db: AsyncSession, uid: UUID) -> list[UUID]:
    query = select(Order.id).where(Order.customer_id == uid)
    return list(await db.scalars(query.order_by(Order.created_at.desc(), Order.id.desc()).limit(1)))


async def timeline(db: AsyncSession, uid: UUID) -> list[str]:
    return list(
        await db.scalars(
            select(OrderEvent.type)
            .where(OrderEvent.order_id == uid)
            .order_by(OrderEvent.id.desc())
            .limit(30)
        )
    )


async def outcomes(db: AsyncSession, ids: list[UUID]) -> dict[UUID, tuple[int, float]]:
    rows = await db.execute(
        select(
            Offer.order_id,
            func.count().filter(Offer.status.in_([OfferStatus.EXPIRED, OfferStatus.DECLINED])),
            func.max(Offer.distance_m).filter(Offer.status == OfferStatus.ACCEPTED),
        )
        .where(Offer.order_id.in_(ids))
        .group_by(Offer.order_id)
    )
    return {uid: (failed, metres or 0) for uid, failed, metres in rows}


async def late_page(db: AsyncSession, now: datetime, after: UUID | None) -> list[Order]:
    query = select(Order).where(active, Order.promised_at < now - timedelta(minutes=5))
    if after:
        query = query.where(Order.id > after)
    return list(await db.scalars(query.order_by(Order.id).limit(100)))


async def earlier_drops(db: AsyncSession, ids: list[UUID]) -> set[UUID]:
    # FIXED: The active pair link is cleared when the first customer receives the order.
    rows = await db.scalars(
        select(OrderEvent.order_id).where(
            OrderEvent.order_id.in_(ids),
            OrderEvent.type == "ROUTE_UPDATED",
            OrderEvent.data["earlier_drop"].as_boolean().is_(True),
        )
    )
    return set(rows)


# ADDED: Both reads use a single checkout and transaction.
async def evidence(
    db: AsyncSession, ids: list[UUID]
) -> tuple[dict[UUID, tuple[int, float]], set[UUID]]:
    return await outcomes(db, ids), await earlier_drops(db, ids)


async def save(db: AsyncSession, rows: list[DelayReport]) -> None:
    for row in rows:
        stmt = insert(DelayReport).values(
            order_id=row.order_id,
            version=row.version,
            reason=row.reason,
            evidence=row.evidence,
            checked_at=row.checked_at,
        )
        await db.execute(
            stmt.on_conflict_do_update(
                index_elements=["order_id", "version", "reason"],
                set_={"checked_at": row.checked_at, "evidence": row.evidence},
            )
        )


async def summary(db: AsyncSession, now: datetime) -> list[DelayReport]:
    query = (
        select(DelayReport)
        .join(Order)
        .where(
            active,
            Order.version == DelayReport.version,
            Order.promised_at < now - timedelta(minutes=5),
        )
        .order_by(DelayReport.order_id, DelayReport.checked_at.desc())
        .ext(distinct_on(DelayReport.order_id))
    )
    return list(await db.scalars(query))


async def reserve(db: AsyncSession, day: date) -> bool:
    # Round up for a fixed short prompt, tool schemas and 384 output tokens.
    units = 50000
    stmt = insert(DailyUsage).values(day=day, reserved=units)
    stmt = stmt.on_conflict_do_update(
        index_elements=["day"],
        set_={"reserved": DailyUsage.reserved + units},
        where=DailyUsage.reserved + units <= 8000000,
    )
    return await db.scalar(stmt.returning(DailyUsage.day)) is not None
