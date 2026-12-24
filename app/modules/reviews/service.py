# ADDED: Derive targets from the delivered order, including on duplicate submissions.
from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.modules.auth.models import Restaurant, Rider, Role
from app.modules.auth.schemas import Actor
from app.modules.orders.models import Status
from app.modules.orders.service import find
from app.modules.reviews import repository
from app.modules.reviews.models import Review
from app.modules.reviews.schemas import Feedback, Rating, ReviewView


async def create(
    db: AsyncSession, actor: Actor, uid: UUID, data: Feedback, now: datetime
) -> ReviewView:
    order = await find(db, uid, actor)
    if order.status != Status.DELIVERED or not order.rider_id:
        raise AppError("REVIEW_UNAVAILABLE", 409, "Only delivered orders can be reviewed")
    target = order.rider_id if data.kind == "rider" else order.restaurant_id
    if data.target_id and data.target_id != target:
        raise AppError("VALIDATION_ERROR", 422, "Review target does not match the order")
    row = Review(
        order_id=uid,
        author_id=actor.id,
        target_id=target,
        stars=data.stars,
        kind=data.kind,
        comment=data.comment,
        created_at=now,
    )
    await repository.save(db, row)
    return ReviewView.model_validate(row)


async def listing(db: AsyncSession, actor: Actor, uid: UUID) -> list[ReviewView]:
    await find(db, uid, actor)
    target = actor.id if actor.role in (Role.RESTAURANT, Role.RIDER) else None
    return [ReviewView.model_validate(row) for row in await repository.listing(db, uid, target)]


async def rating(db: AsyncSession, actor: Actor, kind: str, uid: UUID) -> Rating:
    if (
        kind == "rider"
        and actor.role != Role.ADMIN
        and actor.id != uid
        and not await repository.assigned(db, uid, actor.id)
    ):
        raise AppError("FORBIDDEN", 403, "Access denied")
    if not await db.get(Rider if kind == "rider" else Restaurant, uid):
        raise AppError("NOT_FOUND", 404, "Profile not found")
    return await repository.aggregate(db, kind, uid)
