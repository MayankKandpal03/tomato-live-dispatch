# ADDED: Public restaurant reads use profile fields only.
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.models import Restaurant


async def get(db: AsyncSession, uid: UUID) -> Restaurant | None:
    return await db.get(Restaurant, uid)


async def listing(db: AsyncSession, limit: int, offset: int) -> list[Restaurant]:
    rows = await db.scalars(
        select(Restaurant).order_by(Restaurant.name, Restaurant.id).limit(limit).offset(offset)
    )
    return list(rows)
