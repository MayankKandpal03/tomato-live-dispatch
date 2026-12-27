# ADDED: Quote and creation resolve the same restaurant, destination and entitlement.
import asyncio
import hashlib
import json
from datetime import datetime, timedelta
from math import ceil
from typing import Any
from uuid import UUID, uuid4

from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import State

from app.core.clock import Clock
from app.core.config import Settings
from app.core.db import Database
from app.core.errors import AppError
from app.core.geo import distance_m
from app.modules.auth import service as auth
from app.modules.auth.models import EVALUATION, User
from app.modules.auth.schemas import Actor, Point
from app.modules.dispatch.repository import RECOVERY_DELAY, lock_pair
from app.modules.dispatch.service import release_for_terminal
from app.modules.memberships import service as memberships
from app.modules.orders import otp, repository
from app.modules.orders.cancellation import policy
from app.modules.orders.eta import eta
from app.modules.orders.itinerary import Stop, itinerary
from app.modules.orders.models import Order, PaymentStatus, Status
from app.modules.orders.pricing import fee
from app.modules.orders.schemas import (
    MAX_MONEY,
    Item,
    OrderInput,
    OrderPage,
    OrderView,
    Quote,
    StatusInput,
)
from app.modules.orders.state_machine import authorize, visible
from app.modules.payments.repository import refund_original
from app.modules.restaurants import service as menu
from app.modules.restaurants.repository import RADIUS
from app.modules.riders.location_store import fresh_point, positions
from app.modules.riders.schemas import Position


def digest(data: OrderInput) -> str:
    raw = json.dumps(data.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


async def quote(
    db: AsyncSession, actor: Actor, data: OrderInput, now: datetime, *, locked: User | None = None
) -> tuple[Quote, Point, Point, int, User, str | None, list[Item]]:
    # FIXED: Keep the locked customer in the identity map throughout checkout.
    user = locked or await db.get(User, actor.id)
    if not user:
        raise AppError("FORBIDDEN", 403, "Invalid customer")
    shop = await menu.restaurant(db, data.restaurant_id, actor)
    if not shop.is_open:
        raise AppError("RESTAURANT_CLOSED", 409, "Restaurant is closed")
    drop = menu.home(user)
    load = 0
    if user.sandbox_id == EVALUATION:
        drop = data.drop or drop
        items = [i for i in data.items if isinstance(i, Item)]
        if len(items) != len(data.items):
            raise AppError("INVALID_BASKET", 422, "Evaluation items require a name and price")
    else:
        if (data.drop and data.drop != drop) or (data.address and data.address != user.address):
            raise AppError("ADDRESS_CHANGED", 422, "Use the registered delivery address")
        load, items = await menu.basket(db, shop.id, data.items, now, reserve=locked is not None)
    pickup = Point(lat=shop.lat, lng=shop.lng)
    metres = ceil(distance_m(pickup, drop))
    if metres > RADIUS:
        raise AppError("OUT_OF_RANGE", 422, "Delivery is limited to 18 km")
    term = await memberships.current(db, actor.id, now)
    delivery = fee(metres, term.plan == "PLUS")
    subtotal = sum(item.quantity * item.price for item in items)
    if subtotal + delivery > MAX_MONEY:
        raise AppError("VALIDATION_ERROR", 422, "Total is too large")
    bill = Quote(
        subtotal=subtotal,
        load_g=load,
        total=subtotal + delivery,
        distance_m=metres,
        plan=term.plan,
        delivery_fee=delivery,
        waived_amount=fee(metres, False) - delivery,
        pricing_version=memberships.PRICING_VERSION,
    )
    return bill, pickup, drop, shop.avg_prep_minutes, user, shop.address, items


def view(
    order: Order,
    now: datetime,
    settings: Settings,
    *,
    receipt: bool = False,
    sample: Position | None = None,
    partner: Order | None = None,
    first_pickup: UUID | None = None,
) -> OrderView:
    result = OrderView.model_validate(
        {
            **vars(order),
            "batched": bool(
                order.batched_with and order.status not in (Status.CANCELLED, Status.DELIVERED)
            ),
            "stops_before_you": int(
                bool(
                    order.batched_with
                    and order.batch_last
                    and order.status not in (Status.CANCELLED, Status.DELIVERED)
                )
            ),
            "pickup": {"lat": order.pickup_lat, "lng": order.pickup_lng},
            "drop": {"lat": order.drop_lat, "lng": order.drop_lng},
        }
    )
    if order.payment_status == PaymentStatus.PENDING and order.status == Status.PLACED:
        result.payment_expires_at = order.created_at + timedelta(minutes=15)
    if not receipt:
        active = order.rider_id and order.status not in (Status.CANCELLED, Status.DELIVERED)
        result.stale = bool(
            active
            and (
                not sample or not sample.seen_at or (now - sample.observed_at).total_seconds() > 30
            )
        )
        point = sample.point if sample and not result.stale else None
        # ADDED: Independent jobs can add a pickup without changing this order's version.
        result.pickups_before_you = int(bool(active) and order.status != Status.PICKED_UP)
        if partner and (result.batched or point):
            # FIXED: Show only this customer's stop, including distance via earlier stops.
            stops = itinerary([order, partner], point, first_pickup, settings)
            own = next(s for s in stops if s.order_id == order.id and s.kind == "drop")
            before = stops[: stops.index(own)]
            result.stops_before_you = sum(s.kind == "drop" for s in before)
            result.pickups_before_you = len(before) - result.stops_before_you
            result.eta_seconds = own.eta_seconds
            result.remaining_m = own.distance_m if point else None
        else:
            if point and active:
                result.remaining_m = ceil(
                    distance_m(point, result.drop)
                    if order.status == Status.PICKED_UP
                    else distance_m(point, result.pickup) + order.distance_m
                )
            result.eta_seconds = eta(result, now, settings, point)
        result.otp_ready = bool(
            order.status == Status.PICKED_UP and sample and otp.nearby(sample, result.drop, now)
        )
        if result.eta_seconds is not None:
            result.eta_at = now + timedelta(seconds=result.eta_seconds)
    return result


type LiveOrder = tuple[OrderView, Position | None, bool | None]


async def live_orders(state: State, rows: list[Order]) -> list[LiveOrder]:
    now = state.clock.now()
    active = {
        o.id: o.rider_id
        for o in rows
        if o.rider_id and o.status not in (Status.CANCELLED, Status.DELIVERED)
    }
    try:
        samples = await positions(
            state.redis, set(active.values()), now, state.settings.rider_offline_seconds
        )
    except RedisError:
        samples = None

    partners = {o.id: o.batched_with for o in rows if o.id in active and o.batched_with}
    known = {o.id: o for o in rows}
    # Independent assignments can share a rider too. Read all such trips in one query.
    independent = {uid for key, uid in active.items() if key not in partners}
    if independent and samples:
        trips = await state.db.transaction(lambda s: repository.active_for(s, list(independent)))
        by_rider: dict[UUID, list[UUID]] = {}
        for trip in trips:
            if trip.rider_id and not trip.batched_with:
                by_rider.setdefault(trip.rider_id, []).append(trip.id)
                known.setdefault(trip.id, trip)
        for ids in by_rider.values():
            if len(ids) == 2:
                a, b = ids
                partners[a], partners[b] = b, a
    missing = list(set(partners.values()) - known.keys())
    if missing:
        known.update(await state.db.transaction(lambda s: repository.by_ids(s, missing)))
    paired = [
        o.id for o in rows if o.batched_with and o.id in active and o.status != Status.PICKED_UP
    ]
    first: dict[UUID, UUID] = {}
    if paired:
        first = await state.db.transaction(lambda s: repository.first_pickups(s, paired))

    result = []
    for order in rows:
        sample = None
        offline: bool | None = False
        if order.id in active:
            sample = samples.get(active[order.id]) if samples is not None else None
            offline = (not sample or not sample.seen_at) if samples is not None else None
        partner = known.get(partners[order.id]) if order.id in partners else None
        item = view(
            order,
            now,
            state.settings,
            sample=sample,
            partner=partner,
            first_pickup=first.get(order.id),
        )
        result.append((item, sample, offline))
    return result


async def rider_route(state: State, uid: UUID) -> list[Stop]:
    async def trip(session: AsyncSession) -> tuple[list[Order], UUID | None]:
        rows = await repository.active_for(session, [uid])
        paired = [o.id for o in rows if o.batched_with]
        first = await repository.first_pickups(session, paired) if paired else {}
        return rows, next(iter(first.values()), None)

    point = await fresh_point(state.redis, uid, state.clock, state.settings.rider_offline_seconds)
    if point is None:
        return []
    rows, first = await state.db.transaction(trip)
    return itinerary(rows, point, first, state.settings)


async def current(state: State, order: Order) -> LiveOrder:
    return (await live_orders(state, [order]))[0]


async def create(
    state: State, actor: Actor, data: OrderInput, key: str
) -> tuple[dict[str, Any], bool]:
    db: Database = state.db
    clock: Clock = state.clock
    settings: Settings = state.settings
    request_hash = digest(data)
    # FIXED: A burst of identical retries should occupy one pool slot. PostgreSQL still
    # arbitrates requests with different bodies, later retries and other API processes.
    identity = (actor.id, key, request_hash)
    pending = state.checkouts
    if identity in pending:
        receipt, _ = await asyncio.shield(pending[identity])
        return receipt, True

    async def work(session: AsyncSession) -> tuple[dict[str, Any], bool]:
        claim = await repository.claim(session, actor.id, key, request_hash, clock.now())
        if claim.response is not None:
            return claim.response, True
        user = await auth.lock_customer(session, actor.id)
        now = clock.now()
        bill, pickup, drop, prep, _, pickup_address, items = await quote(
            session, actor, data, now, locked=user
        )
        if data.expected_total is not None and data.expected_total != bill.total:
            raise AppError("PRICE_CHANGED", 409, "Request a new quote")
        order = Order(
            id=uuid4(),
            customer_id=actor.id,
            restaurant_id=data.restaurant_id,
            status=Status.PLACED,
            payment_status=PaymentStatus.PENDING,
            pickup_lat=pickup.lat,
            pickup_lng=pickup.lng,
            drop_lat=drop.lat,
            drop_lng=drop.lng,
            note=data.note,
            address=user.address or data.address,
            pickup_address=pickup_address,
            sandbox_id=user.sandbox_id,
            prep_minutes=prep,
            items=[item.model_dump(mode="json", exclude_none=True) for item in items],
            created_at=now,
            updated_at=now,
            **bill.model_dump(),
        )
        await repository.save(session, order)
        await repository.record(session, order, "ORDER_PLACED", now, actor)
        claim.order_id = order.id
        claim.response = view(order, now, settings, receipt=True).model_dump(mode="json")
        return claim.response, False

    task = asyncio.create_task(db.transaction(work))
    pending[identity] = task
    task.add_done_callback(lambda _: pending.pop(identity))
    return await asyncio.shield(task)


async def find(
    db: AsyncSession, uid: UUID, actor: Actor | None = None, *, lock: bool = False
) -> Order:
    row = await repository.get(db, uid, lock=lock)
    if row is None or (actor and not visible(row, actor)):
        raise AppError("NOT_FOUND", 404, "Order not found")
    return row


async def listing(
    state: State,
    actor: Actor,
    cursor: str | None,
    limit: int,
) -> OrderPage:
    start = None
    if cursor is not None:
        try:
            stamp, uid = cursor.split("|")
            time = datetime.fromisoformat(stamp)
            if not time.tzinfo:
                raise ValueError
            start = (time, UUID(uid))
        except ValueError:
            raise AppError("VALIDATION_ERROR", 422, "Invalid cursor") from None
    rows: list[Order] = await state.db.transaction(
        lambda s: repository.listing(s, actor, start, limit)
    )
    next_cursor = None
    if len(rows) > limit:
        last = rows[limit - 1]
        next_cursor = f"{last.created_at.isoformat()}|{last.id}"
    items = await live_orders(state, rows[:limit])
    return OrderPage(items=[item for item, _, _ in items], next_cursor=next_cursor)


async def change(
    db: AsyncSession,
    order: Order,
    actor: Actor | None,
    data: StatusInput,
    now: datetime,
    settings: Settings,
    partner: Order | None = None,
    redis: Redis | None = None,
) -> None:
    target = data.status
    authorize(order, target, actor)
    # FIXED: Enforce the same pickup and drop sequence promised to both customers.
    if partner and order.batched_with == partner.id:
        if target == Status.PICKED_UP and partner.status in (
            Status.PLACED,
            Status.ACCEPTED,
            Status.READY,
        ):
            first = await repository.first_pickups(db, [order.id])
            if first.get(order.id) == partner.id:
                raise AppError("ROUTE_OUT_OF_ORDER", 409, "Collect the other order first")
        if target == Status.DELIVERED and (order.batch_last or partner.status != Status.PICKED_UP):
            raise AppError("ROUTE_OUT_OF_ORDER", 409, "Complete the earlier stop first")
    # Only isolated evaluation actors can finish with a status-only request.
    evaluation = settings.eval_enabled and order.sandbox_id == EVALUATION
    if target == Status.DELIVERED and not (
        evaluation and actor and actor.id == order.rider_id and data.otp is None
    ):
        if not actor or not redis:
            raise AppError("SERVICE_UNAVAILABLE", 503, "Verification unavailable")
        # The order lock makes verification and the terminal transition single-use.
        await otp.verify(redis, order, actor, data.otp)
    if target in (Status.CANCELLED, Status.DELIVERED):
        await release_for_terminal(db, order, now)
    if target == Status.CANCELLED:
        if order.payment_status == PaymentStatus.PENDING:
            await menu.settle(db, order, now, paid=False)
        terms = policy(order, actor)
        order.cancelled_by = str(actor.id) if actor else "system"
        order.cancel_reason = data.reason or "unspecified"
        order.cancellation_version = terms.policy_version
        order.cancellation_fee = terms.fee
        order.refundable_amount = terms.refundable_amount
        if order.payment_status == PaymentStatus.PAID:
            order.payment_status = PaymentStatus.REFUND_PENDING
            await refund_original(db, order.id)
        order.next_dispatch_at = None
    if target == Status.READY and not order.rider_id:
        # FIXED: The API enqueues immediately after commit. This is the recovery deadline.
        order.next_dispatch_at = now + RECOVERY_DELAY
    setattr(order, target.value.lower() + "_at", now)
    order.status = target
    order.updated_at = now
    order.version += 1
    if target == Status.ACCEPTED:
        order.promised_at = now + timedelta(seconds=view(order, now, settings).eta_seconds or 0)
    await repository.record(
        db,
        order,
        target.value,
        now,
        actor,
        reason=order.cancel_reason,
        version=order.version,
        rider_id=str(order.rider_id) if order.rider_id else None,
    )


async def transition(
    db: Database,
    uid: UUID,
    actor: Actor,
    data: StatusInput,
    clock: Clock,
    settings: Settings,
    redis: Redis,
) -> Order:
    async def work(session: AsyncSession) -> Order | None:
        previous = await find(session, uid)
        other = previous.batched_with
        partner = None
        if other:
            order, partner = await lock_pair(session, uid, other)
        else:
            order = await find(session, uid, lock=True)
        # A new pairing requires starting over in sorted lock order.
        if order.batched_with != other:
            return None
        now = clock.now()
        await change(session, order, actor, data, now, settings, partner, redis)
        if partner and partner.batched_with == order.id:
            if order.status in (Status.CANCELLED, Status.DELIVERED):
                partner.batched_with = None
                partner.batch_last = False
            partner.version += 1
            partner.updated_at = now
            await repository.record(
                session,
                partner,
                "ROUTE_UPDATED",
                now,
                earlier_drop=order.status == Status.DELIVERED,
            )
        return order

    for _ in range(3):
        result = await db.transaction(work)
        if result:
            return result
    raise AppError("SERVICE_UNAVAILABLE", 503, "Route changed, retry shortly")


async def cleanup(db: Database, now: datetime, settings: Settings) -> tuple[int, int]:
    async def work(session: AsyncSession) -> tuple[int, int]:
        expired = await repository.overdue(session, now)
        for order in expired:
            await change(
                session,
                order,
                None,
                StatusInput(status=Status.CANCELLED, reason="unpaid_timeout"),
                now,
                settings,
            )
        return len(expired), await repository.clear_keys(session, now)

    return await db.transaction(work)
