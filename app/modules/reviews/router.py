# ADDED: Reviews are visible only to the author, reviewed party or admin.
from uuid import UUID

from fastapi import APIRouter, Request

from app.modules.auth.deps import DB, CurrentUser, Customer
from app.modules.reviews import service
from app.modules.reviews.schemas import Feedback, Rating, ReviewView

router = APIRouter(prefix="/api", tags=["Reviews"])


@router.post("/orders/{id}/reviews", status_code=201, summary="Review a completed delivery")
async def review(id: UUID, data: Feedback, actor: Customer, db: DB, request: Request) -> ReviewView:
    """
    The owning customer can review the rider and restaurant once each after delivery. Choose
    `kind` and 1–5 stars. The order identifies the target automatically.
    """
    return await db.transaction(
        lambda s: service.create(s, actor, id, data, request.app.state.clock.now())
    )


@router.get("/orders/{id}/reviews", summary="Read feedback on an order")
async def reviews(id: UUID, actor: CurrentUser, db: DB) -> list[ReviewView]:
    """
    The customer and admins can read both reviews. The assigned rider and restaurant can each
    read feedback about themselves.
    """
    return await db.transaction(lambda s: service.listing(s, actor, id))


@router.get("/riders/{id}/rating", summary="Read a rider’s rating")
async def rider_rating(id: UUID, actor: CurrentUser, db: DB) -> Rating:
    """
    Available to the rider, customers with a matching assignment and admins. An unrated rider
    has a count of zero and a null average.
    """
    return await db.transaction(lambda s: service.rating(s, actor, "rider", id))


@router.get("/restaurants/{id}/rating", summary="Read a restaurant’s rating")
async def restaurant_rating(id: UUID, actor: CurrentUser, db: DB) -> Rating:
    """
    Any signed-in user may read the review count and average. An unrated restaurant has a null
    average.
    """
    return await db.transaction(lambda s: service.rating(s, actor, "restaurant", id))
