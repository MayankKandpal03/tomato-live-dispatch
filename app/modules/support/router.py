# ADDED: Questions and operations reports use separate role checks.
from fastapi import APIRouter, Request

from app.core.rate_limit import limit
from app.modules.auth.deps import DB, Admin, CurrentUser
from app.modules.support import jobs, service
from app.modules.support.schemas import Answer, Question, Summary

router = APIRouter(tags=["Support"])


@router.post("/api/support/ask")
async def ask(request: Request, actor: CurrentUser, data: Question) -> Answer:
    await limit(request, "support", actor.id)
    return await service.ask(request.app.state, actor, data)


@router.get("/api/admin/delays")
async def delays(request: Request, db: DB, actor: Admin) -> Summary:
    return await jobs.report(db, request.app.state.clock.now())
