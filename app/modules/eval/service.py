# ADDED: Every evaluation call creates a fresh cohort without usable passwords.
import hmac
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.core.config import Settings
from app.core.db import Database
from app.core.errors import AppError
from app.core.security import issue
from app.modules.auth.models import Role
from app.modules.auth.schemas import Actor
from app.modules.auth.service import create_eval_profiles
from app.modules.eval.schemas import ActorBatch, ActorRequest, Identity, RiderIdentity
from app.modules.memberships.service import grant
from app.modules.orders.models import PaymentStatus, Status
from app.modules.orders.service import find
from app.modules.payments.schemas import Charge, Event


async def seed(db: Database, settings: Settings, clock: Clock, data: ActorRequest) -> ActorBatch:
    counts = (data.riders, data.restaurants, data.customers)
    near = (data.near.lat, data.near.lng)

    # UPDATED: The hook gives customers the same Plus entitlement as normal activation.
    async def create(session: AsyncSession) -> dict[Role, list[UUID]]:
        rows = await create_eval_profiles(session, counts, near, data.rider_capacity)
        await grant(session, rows[Role.CUSTOMER], clock.now())
        return rows

    profiles = await db.transaction(create)

    def token(uid: UUID, role: Role) -> str:
        return issue(settings, uid, role, 1440)

    return ActorBatch(
        riders=[
            RiderIdentity(id=uid, token=token(uid, Role.RIDER), capacity=data.rider_capacity)
            for uid in profiles[Role.RIDER]
        ],
        restaurants=[
            Identity(id=uid, token=token(uid, Role.RESTAURANT)) for uid in profiles[Role.RESTAURANT]
        ],
        customers=[
            Identity(id=uid, token=token(uid, Role.CUSTOMER)) for uid in profiles[Role.CUSTOMER]
        ],
    )


# ADDED: Bind the signed mock event to this customer's stored ID and total.
async def simulate_payment(
    db: Database,
    id: UUID,
    actor: Actor,
    settings: Settings,
    clock: Clock,
    transport: httpx.ASGITransport,
) -> None:
    order = await db.transaction(lambda s: find(s, id, actor))
    if order.status != Status.PLACED or order.payment_status != PaymentStatus.PENDING:
        raise AppError("ORDER_UNAVAILABLE", 409, "This order is not awaiting payment")
    event = Event(
        id=f"demo-{id}", type="payment.succeeded", data=Charge(order_id=id, amount=order.total)
    )
    body = event.model_dump_json().encode()
    stamp = str(int(clock.now().timestamp()))
    secret = settings.webhook_secret.get_secret_value().encode()
    signature = hmac.digest(secret, stamp.encode() + b"." + body, "sha256").hex()
    async with httpx.AsyncClient(transport=transport, base_url="http://demo") as client:
        response = await client.post(
            "/api/payments/webhook",
            content=body,
            headers={
                "X-Signature": f"t={stamp},v1={signature}",
                "Content-Type": "application/json",
            },
        )
    if response.status_code != 200:
        raise AppError("PAYMENT_FAILED", 409, "Refresh the order before retrying")
