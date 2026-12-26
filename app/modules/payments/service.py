# ADDED: Serialize payment, cancellation and refund completion on the order.
from datetime import datetime, timedelta
from functools import partial
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.db import Database
from app.core.errors import AppError
from app.modules.orders.models import PaymentStatus, Status
from app.modules.orders.repository import record
from app.modules.orders.schemas import StatusInput
from app.modules.orders.service import change, find
from app.modules.payments import repository
from app.modules.payments.models import Refund
from app.modules.payments.schemas import Charge
from app.modules.restaurants.service import settle as settle_stock


async def apply(
    db: Database,
    key: str,
    digest: str,
    charge: Charge,
    now: datetime,
    settings: Settings,
    *,
    failed: bool = False,
) -> str:
    async def work(session: AsyncSession) -> str:
        event = await repository.reserve(session, key, digest, charge.order_id, charge.amount, now)
        if not event:
            return "DUPLICATE"
        order = await find(session, charge.order_id, lock=True)
        if charge.amount != order.total:
            raise AppError("AMOUNT_MISMATCH", 422, "Payment amount does not match the order")
        pending = order.payment_status == PaymentStatus.PENDING and order.status == Status.PLACED
        if pending and (failed or now >= order.created_at + timedelta(minutes=15)):
            await change(
                session,
                order,
                None,
                StatusInput(
                    status=Status.CANCELLED, reason="payment_failed" if failed else "unpaid_timeout"
                ),
                now,
                settings,
            )
        if failed:
            event.type = "payment.failed"
            event.outcome = "FAILED"
            return event.outcome
        if order.payment_status != PaymentStatus.PENDING:
            event.outcome = "DOUBLE_PAYMENT"
        elif order.status == Status.CANCELLED:
            event.outcome = "LATE_PAYMENT_REFUND"
            order.payment_status = PaymentStatus.REFUND_PENDING
            order.paid_at = now
        else:
            await settle_stock(session, order, now, paid=True)
            if order.load_g:
                order.next_dispatch_at = now
            order.payment_status = PaymentStatus.PAID
            order.paid_at = now
        if event.outcome != "APPLIED":
            session.add(Refund(event_id=key, amount=charge.amount))
        order.updated_at = now
        order.version += 1
        kind = "PAYMENT_SUCCEEDED" if event.outcome == "APPLIED" else event.outcome
        await record(session, order, kind, now, event_id=key)
        return event.outcome

    return await db.transaction(work)


async def settle_refunds(db: Database, now: datetime) -> int:
    async def settle(session: AsyncSession, uid: UUID, key: str) -> int:
        order = await find(session, uid, lock=True)
        outcome = await repository.complete(session, key, now)
        if not outcome:
            return 0
        if outcome != "DOUBLE_PAYMENT":
            order.payment_status = PaymentStatus.REFUNDED
            order.updated_at = now
            order.version += 1
        await record(session, order, "REFUND_COMPLETED", now, event_id=key)
        return 1

    count = 0
    for uid, key in await db.transaction(repository.pending):
        count += await db.transaction(partial(settle, uid=uid, key=key))
    return count
