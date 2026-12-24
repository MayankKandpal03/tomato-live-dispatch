# ADDED: Demo membership has no payment or renewal side effects.
from typing import Annotated

from fastapi import APIRouter, Header, Request

from app.modules.auth.deps import DB, Customer
from app.modules.memberships import service

router = APIRouter(prefix="/api/memberships", tags=["Memberships"])


@router.get("/me")
async def membership(request: Request, actor: Customer, db: DB) -> service.Term:
    return await db.transaction(
        lambda s: service.current(s, actor.id, request.app.state.clock.now())
    )


@router.post("/activate")
async def activate(
    request: Request,
    actor: Customer,
    db: DB,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
) -> service.Term:
    return await service.activate(
        db, actor.id, service.require_key(idempotency_key), request.app.state.clock
    )
