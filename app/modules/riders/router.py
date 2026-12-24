# ADDED: Location ingestion needs only a verified JWT and Redis.
from uuid import UUID

from fastapi import APIRouter, Request

from app.modules.auth.deps import RiderUser
from app.modules.riders import service
from app.modules.riders.schemas import Ping

router = APIRouter(prefix="/api/riders", tags=["Riders"])


@router.post("/{id}/location")
async def location(id: UUID, data: Ping, actor: RiderUser, request: Request) -> dict[str, bool]:
    state = request.app.state
    await service.ping(state.redis, id, actor, data, state.clock.now())
    return {"received": True, "online": True}
