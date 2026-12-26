# ADDED: Any signed-in role may browse restaurants.
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query

from app.modules.auth.deps import DB, CurrentUser
from app.modules.restaurants import service

router = APIRouter(prefix="/api/restaurants", tags=["Restaurants"])


@router.get("", summary="Browse restaurants")
async def restaurants(
    actor: CurrentUser,
    db: DB,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
) -> list[service.RestaurantInfo]:
    """
    Any signed-in role may browse. Use `offset` and `limit` for pagination. Choose an entry with
    `is_open` set to true for checkout.
    """
    return await db.transaction(lambda s: service.listing(s, limit, offset))


@router.get("/{restaurant_id}", summary="Read restaurant details")
async def restaurant(actor: CurrentUser, db: DB, restaurant_id: UUID) -> service.RestaurantInfo:
    """
    Any signed-in role can retrieve the pickup coordinates, preparation time and opening status
    by restaurant ID.
    """
    return await db.transaction(lambda s: service.restaurant(s, restaurant_id))
