# ADDED: An opt-in mock provider sends a signed event through the actual webhook.

from uuid import UUID

import httpx
from fastapi import APIRouter, Request

from app.modules.auth.deps import DB, Customer
from app.modules.auth.schemas import Point
from app.modules.eval.schemas import ActorBatch, ActorRequest
from app.modules.eval.service import seed, simulate_payment

router = APIRouter(prefix="/api/demo", tags=["Local demo"])


@router.post("/session", status_code=201)
async def session(request: Request, db: DB) -> ActorBatch:
    """Create an isolated practice customer, stocked kitchen and rider with no shared passwords."""
    state = request.app.state
    return await seed(
        db,
        state.settings,
        state.clock,
        ActorRequest(near=Point(lat=28.628, lng=77.218), riders=1, restaurants=1, customers=1),
        demo=True,
    )


@router.post("/orders/{id}/pay", summary="Simulate payment for a demo order")
async def pay(id: UUID, request: Request, actor: Customer, db: DB) -> dict[str, bool]:
    """
    The owning customer can pay a pending `PLACED` order once when demo mode is enabled.
    The server signs a mock event for the stored total. No money moves.
    """
    state = request.app.state
    await simulate_payment(
        db, id, actor, state.settings, state.clock, httpx.ASGITransport(app=request.app)
    )
    return {"received": True}
