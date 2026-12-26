from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request

from app.modules.auth.deps import DB, CurrentUser, Customer
from app.modules.restaurants import service
from app.modules.restaurants.schemas import DishInput, DishView, RestaurantInfo

router = APIRouter(prefix="/api/restaurants", tags=["Restaurants"])


@router.get("", summary="Discover nearby restaurants")
async def restaurants(
    actor: Customer,
    db: DB,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
) -> list[RestaurantInfo]:
    """Live kitchens within 18 km of the registered home, nearest first. Hours are informational."""
    return await db.transaction(lambda s: service.listing(s, actor, limit, offset))


@router.get("/{restaurant_id}", summary="Read restaurant details")
async def restaurant(actor: CurrentUser, db: DB, restaurant_id: UUID) -> RestaurantInfo:
    """Read a nearby live kitchen. Owners can inspect their own unpublished kitchen."""
    return await db.transaction(lambda s: service.restaurant(s, restaurant_id, actor))


@router.get("/{restaurant_id}/menu")
async def menu(restaurant_id: UUID, request: Request, actor: CurrentUser, db: DB) -> list[DishView]:
    """Read prices in paise and remaining portions after holds and today's confirmed sales."""
    return await db.transaction(
        lambda s: service.menu(s, restaurant_id, actor, request.app.state.clock.now())
    )


@router.post("/menu", status_code=201)
async def add_dish(data: DishInput, request: Request, actor: CurrentUser, db: DB) -> DishView:
    """Owners add a distinct dish. The kitchen becomes discoverable at five dishes."""
    return await db.transaction(
        lambda s: service.save(s, actor, data, request.app.state.clock.now())
    )


@router.post("/menu/{dish_id}")
async def edit_dish(
    dish_id: UUID, data: DishInput, request: Request, actor: CurrentUser, db: DB
) -> DishView:
    """Owners replace one menu entry. Changing the daily limit preserves sales and holds."""
    return await db.transaction(
        lambda s: service.save(s, actor, data, request.app.state.clock.now(), dish_id)
    )
