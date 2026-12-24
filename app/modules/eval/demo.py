# ADDED: An opt-in mock provider sends a signed event through the actual webhook.

from uuid import UUID

import httpx
from fastapi import APIRouter, Request

from app.modules.auth.deps import DB, Customer
from app.modules.eval.service import simulate_payment

router = APIRouter(prefix="/api/demo", tags=["Local demo"])


@router.post("/orders/{id}/pay")
async def pay(id: UUID, request: Request, actor: Customer, db: DB) -> dict[str, bool]:
    state = request.app.state
    await simulate_payment(
        db, id, actor, state.settings, state.clock, httpx.ASGITransport(app=request.app)
    )
    return {"received": True}
