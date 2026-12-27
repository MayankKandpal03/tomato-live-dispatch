# ADDED: Keep the original 201 body separate from the current order projection.
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request, Response

from app.core.rate_limit import limit
from app.modules.auth.deps import DB, CurrentUser, Customer
from app.modules.dispatch.queue import enqueue
from app.modules.memberships.service import require_key
from app.modules.orders import otp, service
from app.modules.orders.cancellation import policy
from app.modules.orders.models import Status
from app.modules.orders.schemas import (
    CancellationPolicy,
    OrderInput,
    OrderPage,
    OrderView,
    Quote,
    StatusInput,
)

router = APIRouter(prefix="/api/orders", tags=["Orders"])


@router.post("/quote", summary="Calculate an order total")
async def quote(data: OrderInput, request: Request, actor: Customer, db: DB) -> Quote:
    """
    Send dish_id and quantity. Include both name and price in paise to detect menu changes.
    Evaluation actors send name, price and quantity.
    The server validates the basket and uses your saved home.
    Replace the sample restaurant ID with one from the restaurant list. Quoting creates no
    order.
    """
    result = await db.transaction(
        lambda s: service.quote(s, actor, data, request.app.state.clock.now())
    )
    return result[0]


@router.post(
    "",
    status_code=201,
    response_model=OrderView,
    summary="Place an order",
    responses={
        201: {
            "headers": {
                "Idempotent-Replayed": {
                    "description": "Present with value true when returning a stored receipt.",
                    "schema": {"type": "string", "enum": ["true"]},
                }
            }
        }
    },
)
async def create(
    request: Request,
    response: Response,
    data: OrderInput,
    actor: Customer,
    db: DB,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
) -> dict[str, Any]:
    """
    Customers send the quoted basket and a new `Idempotency-Key` of 1–128 printable ASCII
    characters without spaces. Use `expected_total` to detect a price change.

    For 48 hours, retrying the same body and key returns the original 201 receipt. Changing
    the body under that key returns 422. Read the order by ID for its current status.
    """
    state = request.app.state
    await limit(request, "orders", actor.id)
    body, replay = await service.create(
        db, actor, data, require_key(idempotency_key), state.clock, state.settings
    )
    if replay:
        response.headers["Idempotent-Replayed"] = "true"
    return body


@router.get("", summary="List visible orders")
async def listing(
    request: Request,
    actor: CurrentUser,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> OrderPage:
    """
    Customers, restaurants and riders see their own orders. Admins can see all orders. Results
    are newest first. Pass `next_cursor` as `cursor` for the next page.
    """
    state = request.app.state
    return await service.listing(state, actor, cursor, limit)


@router.get("/{order_id}", summary="Read the current order")
async def get_order(order_id: UUID, request: Request, actor: CurrentUser, db: DB) -> OrderView:
    """
    The owning customer, restaurant, assigned rider and admins can read the order. `total` is in
    paise. `eta_seconds` is the remaining estimate and `eta_at` is UTC. A missing or hidden
    order returns 404.
    """
    order = await db.transaction(lambda s: service.find(s, order_id, actor))
    return (await service.current(request.app.state, order))[0]


@router.get("/{order_id}/cancellation-policy", summary="Preview a cancellation")
async def cancellation(order_id: UUID, actor: CurrentUser, db: DB) -> CancellationPolicy:
    """
    An order participant or admin can check `allowed`, the fee and the refundable amount in
    paise. The status endpoint checks permission again when you submit `CANCELLED`.
    """
    return policy(await db.transaction(lambda s: service.find(s, order_id, actor)), actor)


@router.get("/{order_id}/otp", summary="Read the delivery code")
async def delivery_code(
    order_id: UUID, actor: Customer, request: Request, response: Response, db: DB
) -> dict[str, str | int | None]:
    """Only the customer sees the ten-minute code within 1 km after pickup."""
    response.headers["Cache-Control"] = "private, no-store"
    order = await db.transaction(lambda s: service.find(s, order_id, actor))
    state = request.app.state
    return await otp.customer_code(state.redis, order, state.clock.now())


@router.post("/{order_id}/status", summary="Change an order’s status")
async def transition(
    order_id: UUID, data: StatusInput, request: Request, actor: CurrentUser, db: DB
) -> OrderView:
    """
    The restaurant moves a paid order from `PLACED` to `ACCEPTED`, then to `READY`. Dispatch
    starts in the worker after READY commits. The assigned rider posts `PICKED_UP`, then
    `DELIVERED` with the customer’s six-digit OTP. Evaluation actors may omit the code.

    The customer may cancel while `PLACED`. The restaurant may cancel before pickup. Admins may
    perform legal transitions. An unpaid acceptance or an invalid transition returns 409.
    """
    state = request.app.state
    result = await service.transition(
        db, order_id, actor, data, state.clock, state.settings, state.redis
    )
    if result.status == Status.READY:
        await enqueue(state.redis, order_id, result.dispatch_attempts)
    return (await service.current(state, result))[0]
