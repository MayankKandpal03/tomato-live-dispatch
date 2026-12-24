# ADDED: Exclude the account email and password hash.
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.modules.restaurants import repository


class RestaurantInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    name: str
    lat: float
    lng: float
    avg_prep_minutes: int
    is_open: bool


async def restaurant(db: AsyncSession, uid: UUID) -> RestaurantInfo:
    row = await repository.get(db, uid)
    if not row:
        raise AppError("NOT_FOUND", 404, "Restaurant not found")
    return RestaurantInfo.model_validate(row)


async def listing(db: AsyncSession, limit: int, offset: int) -> list[RestaurantInfo]:
    return [RestaurantInfo.model_validate(r) for r in await repository.listing(db, limit, offset)]
