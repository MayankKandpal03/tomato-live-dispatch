# ADDED: Every evaluation call creates a fresh cohort without usable passwords.
import hmac
from uuid import UUID, uuid4

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.core.config import Settings
from app.core.db import Database
from app.core.errors import AppError
from app.core.security import issue
from app.modules.auth.models import Restaurant, Rider, Role, User
from app.modules.auth.schemas import Actor
from app.modules.auth.service import create_eval_profiles
from app.modules.eval.schemas import ActorBatch, ActorRequest, Identity, RiderIdentity
from app.modules.memberships.service import grant
from app.modules.orders.models import PaymentStatus, Status
from app.modules.orders.service import find
from app.modules.payments.schemas import Charge, Event
from app.modules.restaurants.schemas import DishInput
from app.modules.restaurants.service import save


async def demo_profiles(db: AsyncSession, rows: dict[Role, list[UUID]], clock: Clock) -> None:
    group = uuid4()
    for role in rows:
        user = await db.get(User, rows[role][0])
        if user is None:
            raise RuntimeError("Missing demo participant")
        user.sandbox_id = group
        if role == Role.CUSTOMER:
            user.name = "Ira"
            user.address = "Block C, Connaught Place, New Delhi"
            user.home_lat = 28.6365
            user.home_lng = 77.219
        elif role == Role.RIDER:
            rider = await db.get_one(Rider, user.id)
            rider.sandbox_id = group
            rider.max_load_g = 6000
            user.name = "Ravi"
        else:
            user.address = "Janpath Market, New Delhi"
            shop = await db.get_one(Restaurant, user.id)
            shop.name = user.name = "Janpath Kitchen"
            shop.owner_name = "Asha"
            shop.cuisine = "North Indian"
            shop.description = "Tandoori rolls, rice bowls and cooling drinks."
            shop.opens_at, shop.closes_at = "09:00", "23:00"
            actor = Actor(id=user.id, role=role, expires_at=clock.now())
            for name, desc, size, unit, price in [
                ("Paneer roll", "Grilled paneer, mint chutney and onions", 260, "g", 180),
                ("Dal makhani", "Black lentils simmered with butter", 350, "g", 220),
                ("Jeera rice", "Basmati rice with toasted cumin", 300, "g", 120),
                ("Mango lassi", "Mango, fresh curd and cardamom", 250, "ml", 95),
                ("Chole bowl", "Chickpeas, rice and pickled onion", 450, "g", 210),
            ]:
                dish = DishInput.model_validate(
                    dict(
                        name=name,
                        description=desc,
                        daily_quantity=20,
                        portion_size=size,
                        unit=unit,
                        price=price * 100,
                    )
                )
                await save(db, actor, dish, clock.now())


async def seed(
    db: Database, settings: Settings, clock: Clock, data: ActorRequest, *, demo: bool = False
) -> ActorBatch:
    counts = (data.riders, data.restaurants, data.customers)
    near = (data.near.lat, data.near.lng)

    # UPDATED: The hook gives customers the same Plus entitlement as normal activation.
    async def create(session: AsyncSession) -> dict[Role, list[UUID]]:
        rows = await create_eval_profiles(session, counts, near, data.rider_capacity)
        if demo:
            await demo_profiles(session, rows, clock)
        else:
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
