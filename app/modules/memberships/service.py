# ADDED: Never extend a live term as a side effect of another activation.
from datetime import datetime, timedelta
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.core.db import Database
from app.core.errors import AppError
from app.modules.auth.service import lock_customer
from app.modules.memberships import repository

PLUS_PRICE = 9900
DAYS = 30
BASE_FEE = 3000
EXTRA_KM_FEE = 1000
INCLUDED_METRES = 5000
PRICING_VERSION = 1


class Term(BaseModel):
    price: int = PLUS_PRICE
    days: int = DAYS
    charged: int = 0
    plan: str = "STANDARD"
    starts_at: datetime | None = None
    expires_at: datetime | None = None
    base_fee: int = BASE_FEE
    included_metres: int = INCLUDED_METRES
    extra_km_fee: int = EXTRA_KM_FEE


def require_key(key: str | None) -> str:
    if not key or len(key) > 128 or not key.isascii() or not key.isprintable() or " " in key:
        raise AppError("IDEMPOTENCY_KEY_REQUIRED", 400, "Supply a valid Idempotency-Key")
    return key


async def current(db: AsyncSession, uid: UUID, now: datetime) -> Term:
    row = await repository.current(db, uid)
    if row and row.starts_at <= now < row.expires_at:
        return Term(plan="PLUS", starts_at=row.starts_at, expires_at=row.expires_at, base_fee=0)
    return Term()


async def grant(db: AsyncSession, ids: list[UUID], start: datetime) -> datetime:
    end = start + timedelta(days=DAYS)
    await repository.grant(db, ids, start, end)
    return end


async def activate(db: Database, uid: UUID, key: str, clock: Clock) -> Term:
    async def work(session: AsyncSession) -> Term:
        await lock_customer(session, uid)
        receipt = await repository.receipt(session, uid, key)
        if receipt:
            start, end, charged = receipt.starts_at, receipt.expires_at, receipt.price
        else:
            now = clock.now()
            term = await current(session, uid, now)
            start = term.starts_at or now
            end = term.expires_at or await grant(session, [uid], start)
            charged = 0 if term.expires_at else PLUS_PRICE
            repository.save(session, uid, key, start, end, charged)
        return Term(plan="PLUS", starts_at=start, expires_at=end, base_fee=0, charged=charged)

    return await db.transaction(work)
