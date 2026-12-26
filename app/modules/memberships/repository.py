# ADDED: Caller holds the customer row lock for existing accounts.
from datetime import datetime
from uuid import UUID

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.memberships.models import Activation, Membership


async def current(db: AsyncSession, uid: UUID) -> Membership | None:
    return await db.get(Membership, uid)


async def receipt(db: AsyncSession, uid: UUID, key: str) -> Activation | None:
    return await db.get(Activation, (uid, key))


async def grant(db: AsyncSession, ids: list[UUID], start: datetime, end: datetime) -> None:
    if ids:
        stmt = insert(Membership).values(
            [dict(customer_id=uid, starts_at=start, expires_at=end) for uid in ids]
        )
        await db.execute(
            stmt.on_conflict_do_update(
                index_elements=["customer_id"], set_={"starts_at": start, "expires_at": end}
            )
        )


def save(db: AsyncSession, uid: UUID, key: str, start: datetime, end: datetime, price: int) -> None:
    db.add(Activation(customer_id=uid, key=key, starts_at=start, expires_at=end, price=price))
