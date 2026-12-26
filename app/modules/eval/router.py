# ADDED: The app includes this router only in evaluation mode.
from fastapi import APIRouter, Request

from app.modules.auth.deps import DB
from app.modules.eval import service
from app.modules.eval.schemas import ActorBatch, ActorRequest

router = APIRouter(prefix="/api/eval", tags=["Evaluation"])


@router.post("/actors", summary="Create test accounts")
async def actors(request: Request, data: ActorRequest, db: DB) -> ActorBatch:
    """
    Available without login when evaluation is enabled. Each call creates fresh accounts around
    `near`. Use the returned tokens for the corresponding roles. Riders must submit a location
    before receiving offers.
    """
    return await service.seed(db, request.app.state.settings, request.app.state.clock, data)
