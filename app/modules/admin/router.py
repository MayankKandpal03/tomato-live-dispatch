# ADDED: Admins can replace a pending offer and audit the assignment ledger.
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request
from prometheus_client import Gauge

from app.modules.admin import repository
from app.modules.auth.deps import DB, Admin
from app.modules.dispatch import queue, routing, service
from app.modules.dispatch.models import OfferStatus
from app.modules.dispatch.schemas import Response

router = APIRouter(prefix="/api/admin", tags=["Operations"])
violations = Gauge("dispatch_violations", "Last count from the invariant audit")


@router.get("/invariants", summary="Audit rider capacity and assignments")
async def invariants(
    actor: Admin, db: DB, order_id: Annotated[list[UUID] | None, Query(max_length=25)] = None
) -> dict[str, object]:
    """
    Admins can compare rider counters with orders and offers. Repeat `order_id` up to 25 times
    to include offer timings. The `violations` count always covers the full database.
    """
    result = await db.transaction(repository.invariants)
    violations.set(result["violations"])
    if order_id:
        return {
            **result,
            "attempts": await db.transaction(lambda s: repository.timings(s, order_id)),
        }
    return dict(result)


@router.post("/orders/{id}/reassign", summary="Replace a pending offer")
async def reassign(id: UUID, request: Request, actor: Admin, db: DB) -> Response:
    """
    Admins can release a pending reservation and request a new match. An accepted delivery keeps
    its assigned rider. A missing pending offer returns 409.
    """
    uid, attempt = await service.respond(db, id, OfferStatus.REPLACED, actor, order_id=id)
    if attempt is not None:
        await queue.enqueue(request.app.state.redis, uid, attempt)
    return Response(order_id=uid)


@router.get("/surge", summary="Read recent pickup demand")
async def surge(actor: Admin, request: Request) -> dict[str, object]:
    """
    Admins receive the surge flag and recent waiting orders, free slots and pressure by
    restaurant. Disabled surge returns an empty `zones` list.
    """
    state = request.app.state
    return {
        "enabled": state.settings.surge_enabled,
        "zones": await routing.zones(state.redis) if state.settings.surge_enabled else [],
    }
