# ADDED: Location ingestion needs only a verified JWT and Redis.
from uuid import UUID

from fastapi import APIRouter, Request
from redis.exceptions import RedisError

from app.core.rate_limit import limit
from app.modules.auth.deps import DB, RiderUser
from app.modules.dispatch import queue, repository
from app.modules.dispatch.models import OfferStatus
from app.modules.dispatch.schemas import Pending, Response
from app.modules.dispatch.service import respond
from app.modules.riders import location_store, service
from app.modules.riders.schemas import Ping

router = APIRouter(prefix="/api/riders", tags=["Riders"])


@router.post("/{id}/location")
async def location(id: UUID, data: Ping, actor: RiderUser, request: Request) -> dict[str, bool]:
    state = request.app.state
    service.check_rider(id, actor)
    await limit(request, "location", id)
    await service.ping(state.redis, id, actor, data, state.clock.now())
    return {"received": True, "online": True}


# ADDED: Filter on both the JWT subject and the offer's owner.
@router.get("/{id}/offers")
async def offers(id: UUID, actor: RiderUser, db: DB) -> Pending:
    service.check_rider(id, actor)
    return await db.transaction(lambda session: repository.listing(session, id))


@router.post("/{id}/offers/{offerId}/accept")
async def accept(id: UUID, offerId: UUID, actor: RiderUser, db: DB, request: Request) -> Response:
    service.check_rider(id, actor)
    state = request.app.state
    location = None
    if state.settings.batching_enabled:
        try:
            sample = await location_store.position(
                state.redis, id, state.clock.now(), state.settings.rider_offline_seconds
            )
            if sample and sample.seen_at:
                location = sample.point
        except RedisError:
            location = None
    uid, _ = await respond(
        db, offerId, OfferStatus.ACCEPTED, actor, settings=state.settings, location=location
    )
    return Response(order_id=uid)


@router.post("/{id}/offers/{offerId}/decline")
async def decline(id: UUID, offerId: UUID, actor: RiderUser, db: DB, request: Request) -> Response:
    service.check_rider(id, actor)
    uid, attempt = await respond(db, offerId, OfferStatus.DECLINED, actor)
    if attempt is not None:
        await queue.enqueue(request.app.state.redis, uid, attempt)
    return Response(order_id=uid)
