# ADDED: Demo membership has no payment or renewal side effects.
from typing import Annotated

from fastapi import APIRouter, Header, Request

from app.modules.auth.deps import DB, Customer
from app.modules.memberships import service

router = APIRouter(prefix="/api/memberships", tags=["Memberships"])


@router.get("/me", summary="Read your delivery plan")
async def membership(request: Request, actor: Customer, db: DB) -> service.Term:
    """
    Customers can inspect their current term and delivery prices. Amounts are in paise and
    included distance is in metres.
    """
    return await db.transaction(
        lambda s: service.current(s, actor.id, request.app.state.clock.now())
    )


@router.post("/activate", summary="Buy Plus with a mock charge")
async def activate(
    request: Request,
    actor: Customer,
    db: DB,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
) -> service.Term:
    """
    Customers provide an `Idempotency-Key` for a mock ₹99 purchase.
    A new term waives the base fee for 30 days. Retrying the same key returns the original term.
    """
    return await service.activate(
        db, actor.id, service.require_key(idempotency_key), request.app.state.clock
    )
