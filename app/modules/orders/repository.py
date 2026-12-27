# ADDED: Claims, order changes and their audit events share the caller's transaction.
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select, tuple_
from sqlalchemy.dialects.postgresql import distinct_on, insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.modules.auth.models import Role
from app.modules.auth.schemas import Actor
from app.modules.orders.models import Order, OrderEvent, OrderKey, PaymentStatus, Status


async def claim(db: AsyncSession, uid: UUID, key: str, digest: str, now: datetime) -> OrderKey:
    stmt = insert(OrderKey).values(
        user_id=uid, key=key, request_hash=digest, expires_at=now + timedelta(hours=48)
    )
    # FIXED: Simultaneous replays wait for the creator, then read the receipt in parallel.
    stmt = stmt.on_conflict_do_nothing(index_elements=["user_id", "key"])
    try:
        row = await db.scalar(stmt.returning(OrderKey))
        if row is None:
            row = await db.get(OrderKey, (uid, key))
        if row and row.expires_at <= now:
            # Another request may have renewed the key while we waited.
            row = await db.get(OrderKey, (uid, key), with_for_update=True, populate_existing=True)
            if row and row.expires_at <= now:
                row.request_hash = digest
                row.expires_at = now + timedelta(hours=48)
                row.order_id = row.response = None
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) == "55P03":
            raise AppError("IDEMPOTENCY_IN_PROGRESS", 409, "Try again shortly") from exc
        raise
    if row is None:
        raise AppError("IDEMPOTENCY_IN_PROGRESS", 409, "Try again shortly")
    if row.request_hash != digest:
        raise AppError("IDEMPOTENCY_KEY_REUSED", 422, "Key belongs to a different request")
    return row


async def save(db: AsyncSession, order: Order) -> None:
    db.add(order)
    await db.flush()


async def record(
    db: AsyncSession,
    order: Order,
    kind: str,
    now: datetime,
    actor: Actor | None = None,
    **data: Any,
) -> int:
    event = OrderEvent(
        order_id=order.id,
        type=kind,
        created_at=now,
        data=data,
        actor_id=actor.id if actor else None,
        actor_role=actor.role.value if actor else "system",
    )
    db.add(event)
    await db.flush()
    return event.id


async def get(db: AsyncSession, uid: UUID, *, lock: bool = False) -> Order | None:
    # Lock orders before offers and riders to serialize competing state changes.
    return await db.get(Order, uid, with_for_update=lock, populate_existing=lock)


async def by_ids(db: AsyncSession, ids: list[UUID]) -> dict[UUID, Order]:
    rows = await db.scalars(select(Order).where(Order.id.in_(ids)))
    return {row.id: row for row in rows}


async def listing(
    db: AsyncSession, actor: Actor, cursor: tuple[datetime, UUID] | None, limit: int
) -> list[Order]:
    query = select(Order)
    column = {
        Role.CUSTOMER: Order.customer_id,
        Role.RESTAURANT: Order.restaurant_id,
        Role.RIDER: Order.rider_id,
    }.get(actor.role)
    if column is not None:
        query = query.where(column == actor.id)
    if actor.role == Role.RESTAURANT:
        query = query.where((Order.payment_status != PaymentStatus.PENDING) | (Order.load_g == 0))
    if cursor:
        query = query.where(tuple_(Order.created_at, Order.id) < cursor)
    rows = await db.scalars(
        query.order_by(Order.created_at.desc(), Order.id.desc()).limit(limit + 1)
    )
    return list(rows)


async def overdue(db: AsyncSession, now: datetime) -> list[Order]:
    # Independent workers can take disjoint pages.
    rows = await db.scalars(
        select(Order)
        .where(
            Order.created_at <= now - timedelta(minutes=15),
            Order.status == Status.PLACED,
            Order.payment_status == PaymentStatus.PENDING,
        )
        .order_by(Order.id)
        .limit(100)
        .with_for_update(skip_locked=True)
    )
    return list(rows)


async def clear_keys(db: AsyncSession, now: datetime) -> int:
    page = (
        select(OrderKey.user_id, OrderKey.key)
        .where(OrderKey.expires_at <= now)
        .limit(500)
        .with_for_update(skip_locked=True)
    )
    deleted = await db.scalars(
        delete(OrderKey)
        .where(tuple_(OrderKey.user_id, OrderKey.key).in_(page))
        .returning(OrderKey.key)
    )
    return len(deleted.all())


# ADDED: Lock and recheck before recording an offline incident.
async def active_for(db: AsyncSession, riders: list[UUID]) -> list[Order]:
    return list(
        await db.scalars(
            select(Order).where(
                Order.rider_id.in_(riders),
                Order.status.not_in([Status.DELIVERED, Status.CANCELLED]),
            )
        )
    )


async def flag_offline(db: AsyncSession, previous: Order, now: datetime) -> None:
    order = await get(db, previous.id, lock=True)
    if (
        order
        and order.rider_id == previous.rider_id
        and order.status not in (Status.DELIVERED, Status.CANCELLED)
    ):
        await record(db, order, "RIDER_OFFLINE", now)


# ADDED: The paired orders share one immutable pickup decision.
async def first_pickups(db: AsyncSession, ids: list[UUID]) -> dict[UUID, UUID]:
    events = await db.scalars(
        select(OrderEvent)
        .where(OrderEvent.order_id.in_(ids), OrderEvent.type.in_(["BATCHED", "ASSIGNED"]))
        .ext(distinct_on(OrderEvent.order_id))
        .order_by(OrderEvent.order_id, OrderEvent.id.desc())
    )
    return {e.order_id: UUID(e.data["first_pickup"]) for e in events if e.data.get("first_pickup")}


# FIXED: The caller holds the order lock. An offer ends a continuous shortage.
async def shortage(db: AsyncSession, uid: UUID) -> bool:
    last = await db.scalar(
        select(OrderEvent.type)
        .where(
            OrderEvent.order_id == uid, OrderEvent.type.in_(["OFFER_CREATED", "NO_RIDER_AVAILABLE"])
        )
        .order_by(OrderEvent.id.desc())
        .limit(1)
    )
    return last == "NO_RIDER_AVAILABLE"
