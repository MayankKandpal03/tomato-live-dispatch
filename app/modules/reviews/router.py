# ADDED: Reviews are visible only to the author, reviewed party or admin.
from uuid import UUID

from fastapi import APIRouter, Request

from app.modules.auth.deps import DB, CurrentUser, Customer
from app.modules.reviews import service
from app.modules.reviews.schemas import Feedback, Rating, ReviewView

router = APIRouter(prefix="/api", tags=["Reviews"])


@router.post("/orders/{id}/reviews", status_code=201)
async def review(id: UUID, data: Feedback, actor: Customer, db: DB, request: Request) -> ReviewView:
    return await db.transaction(
        lambda s: service.create(s, actor, id, data, request.app.state.clock.now())
    )


@router.get("/orders/{id}/reviews")
async def reviews(id: UUID, actor: CurrentUser, db: DB) -> list[ReviewView]:
    return await db.transaction(lambda s: service.listing(s, actor, id))


@router.get("/riders/{id}/rating")
async def rider_rating(id: UUID, actor: CurrentUser, db: DB) -> Rating:
    return await db.transaction(lambda s: service.rating(s, actor, "rider", id))


@router.get("/restaurants/{id}/rating")
async def restaurant_rating(id: UUID, actor: CurrentUser, db: DB) -> Rating:
    return await db.transaction(lambda s: service.rating(s, actor, "restaurant", id))
