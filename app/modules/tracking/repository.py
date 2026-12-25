# ADDED: Publish only committed changes. Consumers always read the latest state.
from datetime import datetime
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.orders.models import Order, OrderEvent, Status


async def unpublished(db: AsyncSession) -> list[OrderEvent]:
    return list(
        await db.scalars(
            select(OrderEvent)
            .where(OrderEvent.published_at.is_(None))
            .order_by(OrderEvent.id)
            .limit(250)
        )
    )


async def published(db: AsyncSession, ids: list[int], now: datetime) -> None:
    await db.execute(update(OrderEvent).where(OrderEvent.id.in_(ids)).values(published_at=now))


async def watched(db: AsyncSession, ids: list[UUID]) -> dict[UUID, Order]:
    rows = await db.scalars(select(Order).where(Order.id.in_(ids)))
    return {row.id: row for row in rows}


# FIXED: There are at most four legal stage changes per connected order.
async def stages(db: AsyncSession, uid: UUID, after: int, before: int) -> list[OrderEvent]:
    rows = await db.scalars(
        select(OrderEvent)
        .where(OrderEvent.order_id == uid, OrderEvent.type.in_([s.value for s in Status]))
        .order_by(OrderEvent.id)
    )
    return [row for row in rows if after < row.data.get("version", 0) < before]
