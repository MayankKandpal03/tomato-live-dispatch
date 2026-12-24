# ADDED: A rejected payment rolls back its unique event claim.
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.payments.models import Refund, WebhookEvent


async def reserve(
    db: AsyncSession, event_id: str, digest: str, uid: UUID, amount: int, now: datetime
) -> WebhookEvent | None:
    stmt = (
        insert(WebhookEvent)
        .values(
            event_id=event_id,
            type="payment.succeeded",
            payload={"order_id": str(uid), "amount": amount},
            signature_hash=digest,
            order_id=uid,
            received_at=now,
            amount=amount,
            outcome="APPLIED",
        )
        .on_conflict_do_nothing()
    )
    return await db.scalar(stmt.returning(WebhookEvent))


async def refund_original(db: AsyncSession, uid: UUID) -> None:
    charge = await db.scalar(
        select(WebhookEvent).where(WebhookEvent.order_id == uid, WebhookEvent.outcome == "APPLIED")
    )
    if charge:
        db.add(Refund(event_id=charge.event_id, amount=charge.amount))


async def pending(db: AsyncSession) -> list[tuple[UUID, str]]:
    rows = await db.execute(
        select(WebhookEvent.order_id, Refund.event_id)
        .join(Refund)
        .where(Refund.completed_at.is_(None))
        .order_by(Refund.event_id)
        .limit(100)
    )
    return [(uid, key) for uid, key in rows]


async def complete(db: AsyncSession, key: str, now: datetime) -> str | None:
    # Called with the order locked. Only the first worker records settlement.
    refund = await db.get(Refund, key, with_for_update=True)
    if not refund or refund.completed_at:
        return None
    refund.completed_at = now
    return await db.scalar(select(WebhookEvent.outcome).where(WebhookEvent.event_id == key))
