# ADDED: Keep the original 201 body separate from the current order projection.
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Header, Query, Request, Response

from app.core.rate_limit import limit
from app.modules.auth.deps import DB, CurrentUser, Customer
from app.modules.dispatch.queue import enqueue
from app.modules.memberships.service import require_key
from app.modules.orders import service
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


@router.post("/quote")
async def quote(data: OrderInput, request: Request, actor: Customer, db: DB) -> Quote:
    result = await db.transaction(
        lambda s: service.quote(s, actor, data, request.app.state.clock.now())
    )
    return result[0]


@router.post("", status_code=201, response_model=OrderView)
async def create(
    request: Request,
    response: Response,
    data: OrderInput,
    actor: Customer,
    db: DB,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
) -> dict[str, Any]:
    state = request.app.state
    await limit(request, "orders", actor.id)
    body, replay = await service.create(
        db, actor, data, require_key(idempotency_key), state.clock, state.settings
    )
    if replay:
        response.headers["Idempotent-Replayed"] = "true"
    return body


@router.get("")
async def listing(
    request: Request,
    actor: CurrentUser,
    db: DB,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> OrderPage:
    state = request.app.state
    return await db.transaction(
        lambda s: service.listing(s, actor, cursor, limit, state.clock.now(), state.settings)
    )


@router.get("/{order_id}")
async def get_order(order_id: UUID, request: Request, actor: CurrentUser, db: DB) -> OrderView:
    order = await db.transaction(lambda s: service.find(s, order_id, actor))
    return service.view(order, request.app.state.clock.now(), request.app.state.settings)


@router.get("/{order_id}/cancellation-policy")
async def cancellation(order_id: UUID, actor: CurrentUser, db: DB) -> CancellationPolicy:
    return policy(await db.transaction(lambda s: service.find(s, order_id, actor)), actor)


@router.post("/{order_id}/status")
async def transition(
    order_id: UUID, data: StatusInput, request: Request, actor: CurrentUser, db: DB
) -> OrderView:
    state = request.app.state
    result = await service.transition(db, order_id, actor, data, state.clock, state.settings)
    if result.status == Status.READY:
        await enqueue(state.redis, order_id, 0)
    return result
