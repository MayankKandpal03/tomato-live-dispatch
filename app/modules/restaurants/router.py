# ADDED: Any signed-in role may browse restaurants.
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query

from app.modules.auth.deps import DB, CurrentUser
from app.modules.restaurants import service

router = APIRouter(prefix="/api/restaurants", tags=["Restaurants"])


@router.get("")
async def restaurants(
    actor: CurrentUser,
    db: DB,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
) -> list[service.RestaurantInfo]:
    return await db.transaction(lambda s: service.listing(s, limit, offset))


@router.get("/{restaurant_id}")
async def restaurant(actor: CurrentUser, db: DB, restaurant_id: UUID) -> service.RestaurantInfo:
    return await db.transaction(lambda s: service.restaurant(s, restaurant_id))
