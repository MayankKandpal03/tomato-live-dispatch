from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.models import EVALUATION, Restaurant, User
from app.modules.auth.schemas import Point
from app.modules.restaurants.models import Dish

MIN_DISHES = 5
RADIUS = 18000


# ADDED: Checkout needs the owner's sandbox and address on every menu lookup.
async def with_owner(db: AsyncSession, uid: UUID) -> tuple[Restaurant, User] | None:
    row = (
        await db.execute(select(Restaurant, User).join(User).where(Restaurant.id == uid))
    ).one_or_none()
    return (row[0], row[1]) if row else None


async def listing(
    db: AsyncSession, home: Point, sandbox_id: UUID | None, limit: int, offset: int
) -> list[tuple[Restaurant, str | None, float]]:
    # Filter before pagination using the same haversine as checkout.
    rad = func.radians
    arc = func.power(func.sin(rad(Restaurant.lat - home.lat) / 2), 2) + func.cos(
        rad(home.lat)
    ) * func.cos(rad(Restaurant.lat)) * func.power(func.sin(rad(Restaurant.lng - home.lng) / 2), 2)
    distance = 12742000 * func.asin(func.sqrt(func.least(1.0, arc)))
    count = select(func.count(Dish.id)).where(Dish.restaurant_id == Restaurant.id).scalar_subquery()
    stmt = (
        select(Restaurant, User.address, distance)
        .join(User, User.id == Restaurant.id)
        .where(Restaurant.is_open, User.sandbox_id == sandbox_id, distance <= RADIUS)
    )
    if sandbox_id != EVALUATION:
        stmt = stmt.where(count >= MIN_DISHES)
    rows = await db.execute(
        stmt.order_by(distance, Restaurant.name, Restaurant.id).limit(limit).offset(offset)
    )
    return [(shop, address, metres) for shop, address, metres in rows]


async def dishes(
    db: AsyncSession, uid: UUID, ids: list[UUID] | None = None, *, lock: bool = False
) -> list[Dish]:
    query = select(Dish).where(Dish.restaurant_id == uid).order_by(Dish.id)
    if ids is not None:
        query = query.where(Dish.id.in_(ids))
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return list(await db.scalars(query))


async def published(db: AsyncSession, uid: UUID) -> bool:
    count = await db.scalar(select(func.count()).select_from(Dish).where(Dish.restaurant_id == uid))
    return bool(count and count >= MIN_DISHES)
