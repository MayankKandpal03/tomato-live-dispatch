# ADDED: Location ingestion needs only a verified JWT and Redis.
from uuid import UUID

from fastapi import APIRouter, Request

from app.core.rate_limit import limit
from app.modules.auth.deps import DB, RiderUser
from app.modules.dispatch import queue, repository
from app.modules.dispatch.models import OfferStatus
from app.modules.dispatch.schemas import Pending, Response
from app.modules.dispatch.service import respond
from app.modules.riders import jobs, service
from app.modules.riders.schemas import Ping

router = APIRouter(prefix="/api/riders", tags=["Riders"])


@router.post("/{id}/location")
async def location(id: UUID, data: Ping, actor: RiderUser, request: Request) -> dict[str, bool]:
    state = request.app.state
    service.check_rider(id, actor)
    await limit(request, "location", id)
    await service.ping(state.redis, actor, data, state.clock.now())
    return {"received": True, "online": True}


@router.post("/{id}/offline")
async def offline(id: UUID, actor: RiderUser, db: DB, request: Request) -> dict[str, bool]:
    service.check_rider(id, actor)
    await limit(request, "location", id)
    state = request.app.state
    await jobs.go_offline(db, state.redis, state.clock, state.settings, id)
    return {"online": False}


# ADDED: Filter on both the JWT subject and the offer's owner.
@router.get("/{id}/offers")
async def offers(id: UUID, actor: RiderUser, db: DB) -> Pending:
    service.check_rider(id, actor)
    return await db.transaction(lambda session: repository.listing(session, id))


@router.post("/{id}/offers/{offerId}/accept")
async def accept(id: UUID, offerId: UUID, actor: RiderUser, db: DB, request: Request) -> Response:
    service.check_rider(id, actor)
    state = request.app.state
    uid, _ = await respond(
        db,
        offerId,
        OfferStatus.ACCEPTED,
        actor,
        settings=state.settings,
        redis=state.redis,
        clock=state.clock,
    )
    return Response(order_id=uid)


@router.post("/{id}/offers/{offerId}/decline")
async def decline(id: UUID, offerId: UUID, actor: RiderUser, db: DB, request: Request) -> Response:
    service.check_rider(id, actor)
    uid, attempt = await respond(db, offerId, OfferStatus.DECLINED, actor)
    if attempt is not None:
        await queue.enqueue(request.app.state.redis, uid, attempt)
    return Response(order_id=uid)
