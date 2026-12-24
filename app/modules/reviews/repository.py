# ADDED: Feedback text and public aggregates use different queries.
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.orders.models import Order
from app.modules.reviews.models import Review
from app.modules.reviews.schemas import Rating


async def save(db: AsyncSession, review: Review) -> None:
    db.add(review)
    await db.flush()


async def listing(db: AsyncSession, uid: UUID, target: UUID | None) -> list[Review]:
    query = select(Review).where(Review.order_id == uid)
    if target:
        query = query.where(Review.target_id == target)
    return list(await db.scalars(query.order_by(Review.created_at)))


async def assigned(db: AsyncSession, rider: UUID, customer: UUID) -> bool:
    return (
        await db.scalar(
            select(Order.id).where(Order.rider_id == rider, Order.customer_id == customer).limit(1)
        )
        is not None
    )


async def aggregate(db: AsyncSession, kind: str, uid: UUID) -> Rating:
    query = select(func.count(), func.round(func.avg(Review.stars), 2)).where(
        Review.kind == kind, Review.target_id == uid
    )
    count, average = (await db.execute(query)).one()
    return Rating(count=count, average=average)
