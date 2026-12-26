from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from math import ceil
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.geo import distance_m
from app.modules.auth.models import EVALUATION, Restaurant, Role, User
from app.modules.auth.schemas import Actor, Point
from app.modules.restaurants import repository
from app.modules.restaurants.models import Dish
from app.modules.restaurants.schemas import DishInput, DishView, RestaurantInfo

if TYPE_CHECKING:
    from app.modules.orders.models import Order
    from app.modules.orders.schemas import Item


def day(now: datetime) -> date:
    return now.astimezone(timezone(timedelta(hours=5, minutes=30))).date()


def home(user: User) -> Point:
    if user.home_lat is None or user.home_lng is None:
        raise AppError("LOCATION_REQUIRED", 422, "Save a delivery address and location first")
    return Point(lat=user.home_lat, lng=user.home_lng)


async def listing(db: AsyncSession, actor: Actor, limit: int, offset: int) -> list[RestaurantInfo]:
    user = await db.get(User, actor.id)
    if not user or user.role != Role.CUSTOMER:
        raise AppError("FORBIDDEN", 403, "Customer account required")
    rows = await repository.listing(db, home(user), user.sandbox_id, limit, offset)
    return [
        RestaurantInfo.model_validate(shop).model_copy(
            update={"address": address, "distance_m": ceil(metres)}
        )
        for shop, address, metres in rows
    ]


async def restaurant(db: AsyncSession, uid: UUID, actor: Actor) -> RestaurantInfo:
    shop = await db.get(Restaurant, uid)
    owner = await db.get(User, uid)
    if not shop or not owner:
        raise AppError("NOT_FOUND", 404, "Restaurant not found")
    info = RestaurantInfo.model_validate(shop)
    info.address = owner.address
    info.is_open = shop.is_open and (
        owner.sandbox_id == EVALUATION or await repository.published(db, uid)
    )
    if actor.role == Role.CUSTOMER:
        customer = await db.get(User, actor.id)
        if not customer or customer.sandbox_id != owner.sandbox_id or not info.is_open:
            raise AppError("NOT_FOUND", 404, "Restaurant not available")
        info.distance_m = ceil(distance_m(Point(lat=shop.lat, lng=shop.lng), home(customer)))
        if info.distance_m > repository.RADIUS and customer.sandbox_id != EVALUATION:
            raise AppError("OUT_OF_RANGE", 422, "Delivery is limited to 18 km")
    elif actor.id != uid and actor.role != Role.ADMIN:
        raise AppError("FORBIDDEN", 403, "Access denied")
    return info


def sold_today(row: Dish, now: datetime) -> int:
    return row.sold if row.stock_day == day(now) else 0


def reset_sales(row: Dish, now: datetime) -> None:
    # A hold can span midnight. Only yesterday's sales stop counting.
    if row.stock_day < day(now):
        row.sold = 0
        row.stock_day = day(now)


def view(row: Dish, now: datetime) -> DishView:
    remaining = row.daily_quantity - sold_today(row, now) - row.held
    return DishView(**vars(row), remaining=remaining, orderable=row.available and remaining > 0)


async def menu(db: AsyncSession, uid: UUID, actor: Actor, now: datetime) -> list[DishView]:
    await restaurant(db, uid, actor)
    rows = await repository.dishes(db, uid)
    return [view(row, now) for row in sorted(rows, key=lambda d: d.name_key)]


async def save(
    db: AsyncSession, actor: Actor, data: DishInput, now: datetime, dish_id: UUID | None = None
) -> DishView:
    if actor.role != Role.RESTAURANT:
        raise AppError("FORBIDDEN", 403, "Restaurant required")
    fields = data.model_dump()
    fields.update(name_key=" ".join(data.name.casefold().split()), portion_g=data.grams())
    if dish_id is None:
        row = Dish(restaurant_id=actor.id, stock_day=day(now), **fields)
        db.add(row)
    else:
        rows = await repository.dishes(db, actor.id, [dish_id], lock=True)
        if not rows:
            raise AppError("NOT_FOUND", 404, "Dish not found")
        row = rows[0]
        reset_sales(row, now)
        if data.daily_quantity < row.sold + row.held:
            raise AppError(
                "STOCK_COMMITTED", 409, "Daily stock cannot be below sales and current holds"
            )
        for key, value in fields.items():
            setattr(row, key, value)
    await db.flush()
    return view(row, now)


async def basket(
    db: AsyncSession, uid: UUID, items: list[Item], now: datetime, *, reserve: bool
) -> int:
    ids = [i.dish_id for i in items if i.dish_id]
    if len(set(ids)) != len(items):
        raise AppError("INVALID_BASKET", 422, "Use each menu dish once")
    rows = await repository.dishes(db, uid, ids, lock=reserve)
    pairs = {i.dish_id: i for i in items}
    if len(rows) != len(items):
        raise AppError("INVALID_BASKET", 422, "Choose dishes from this restaurant")
    grams = 0
    for row in rows:
        item = pairs[row.id]
        if row.name != item.name or row.price != item.price:
            raise AppError("PRICE_CHANGED", 409, "The menu changed. Review the latest prices.")
        if (
            not row.available
            or item.quantity > row.daily_quantity - sold_today(row, now) - row.held
        ):
            raise AppError("OUT_OF_STOCK", 409, f"{row.name} has insufficient portions left")
        grams += row.portion_g * item.quantity
        if reserve:
            reset_sales(row, now)
            row.held += item.quantity
    if grams > 1000000:
        raise AppError("LOAD_TOO_LARGE", 422, "Split this order into smaller loads")
    return grams


async def settle(db: AsyncSession, order: Order, now: datetime, *, paid: bool) -> None:
    # Lock the order before its dishes, in ID order.
    if not order.load_g:
        return
    amounts = {UUID(i["dish_id"]): i["quantity"] for i in order.items}
    for row in await repository.dishes(db, order.restaurant_id, list(amounts), lock=True):
        quantity = amounts[row.id]
        row.held -= quantity
        if paid:
            reset_sales(row, now)
            row.sold += quantity
