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


@router.get("/invariants")
async def invariants(
    actor: Admin, db: DB, order_id: Annotated[list[UUID] | None, Query(max_length=25)] = None
) -> dict[str, object]:
    result = await db.transaction(repository.invariants)
    violations.set(result["violations"])
    if order_id:
        return {
            **result,
            "attempts": await db.transaction(lambda s: repository.timings(s, order_id)),
        }
    return dict(result)


@router.post("/orders/{id}/reassign")
async def reassign(id: UUID, request: Request, actor: Admin, db: DB) -> Response:
    uid, attempt = await service.respond(db, id, OfferStatus.REPLACED, actor, order_id=id)
    if attempt is not None:
        await queue.enqueue(request.app.state.redis, uid, attempt)
    return Response(order_id=uid)


@router.get("/surge")
async def surge(actor: Admin, request: Request) -> dict[str, object]:
    state = request.app.state
    return {
        "enabled": state.settings.surge_enabled,
        "zones": await routing.zones(state.redis) if state.settings.surge_enabled else [],
    }
