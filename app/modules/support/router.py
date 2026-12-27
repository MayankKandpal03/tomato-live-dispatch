# ADDED: Questions and operations reports use separate role checks.
from fastapi import APIRouter, Request

from app.core.rate_limit import limit
from app.modules.auth.deps import DB, Admin, CurrentUser
from app.modules.support import jobs, service
from app.modules.support.schemas import Answer, Question, Summary

router = APIRouter(tags=["Support"])


@router.post("/api/support/ask", summary="Ask about an order or delay")
async def ask(request: Request, actor: CurrentUser, data: Question) -> Answer:
    """
    Customers can ask “Where is my order?” or “Why is it late?” without an ID to select their
    latest active order, or their most recent order if none are active.
    Admins must provide `order_id`. `tools_used` lists the order lookups.
    `fallback` indicates local tool selection.
    """
    await limit(request, "support", actor.id)
    return await service.ask(request.app.state, actor, data)


@router.get("/api/admin/delays", summary="Review current delivery delays")
async def delays(request: Request, db: DB, actor: Admin) -> Summary:
    """
    Admins receive counts and up to 20 examples with evidence. The worker classifies active
    orders more than five minutes past the promised arrival.
    """
    return await jobs.report(db, request.app.state.clock.now())
