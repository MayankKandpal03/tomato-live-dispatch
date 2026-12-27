# ADDED: Location ingestion needs only a verified JWT and Redis.
from uuid import UUID

from fastapi import APIRouter, Request

from app.core.rate_limit import limit
from app.modules.auth.deps import DB, RiderUser
from app.modules.dispatch import queue, repository
from app.modules.dispatch.models import OfferStatus
from app.modules.dispatch.schemas import OfferDetails, Pending, Response
from app.modules.dispatch.service import respond
from app.modules.orders.itinerary import Stop
from app.modules.orders.service import rider_route
from app.modules.riders import jobs, service
from app.modules.riders.schemas import Ping

router = APIRouter(prefix="/api/riders", tags=["Riders"])


@router.post("/{id}/location", summary="Send a rider location")
async def location(id: UUID, data: Ping, actor: RiderUser, request: Request) -> dict[str, bool]:
    """
    Use your own rider ID and token. Send coordinates every five seconds. The optional `ts` is a
    Unix timestamp in seconds (including fractions) or milliseconds. A delayed fix can renew
    presence without replacing a newer position. Dispatch requires a recent fix and heartbeat.
    """
    state = request.app.state
    service.check_rider(id, actor)
    await limit(request, "location", id)
    await service.ping(
        state.redis, actor, data, state.clock.now(), state.settings.rider_offline_seconds
    )
    return {"received": True, "online": True}


@router.post("/{id}/offline", summary="End a rider shift")
async def offline(id: UUID, actor: RiderUser, db: DB, request: Request) -> dict[str, bool]:
    """
    Use your own rider ID and token with no request body. Sign-off removes search eligibility
    and releases pending offers for redispatch. Accepted deliveries stay assigned.
    A rider who stops sending pings goes offline after 60 seconds.
    """
    service.check_rider(id, actor)
    await limit(request, "location", id)
    state = request.app.state
    await jobs.go_offline(db, state.redis, state.clock, state.settings, id)
    return {"online": False}


@router.get("/{id}/route", summary="Plan assigned stops")
async def next_stops(id: UUID, actor: RiderUser, request: Request) -> list[Stop]:
    """Only the assigned rider can see the stops. A fresh position is required.
    Distance and ETA are cumulative. A confirmed batch keeps its agreed pickup and drop order.
    """
    service.check_rider(id, actor)
    return await rider_route(request.app.state, id)


# ADDED: Filter on both the JWT subject and the offer's owner.
@router.get("/{id}/offers", summary="List pending rider offers")
async def offers(id: UUID, actor: RiderUser, db: DB) -> Pending:
    """
    The rider named in the path receives unexpired offers. Use the returned `offer_id` when
    accepting or declining. An empty list means there is no pending offer.
    """
    service.check_rider(id, actor)
    return await db.transaction(lambda session: repository.listing(session, id))


@router.get("/{id}/offers/details")
async def offer_details(id: UUID, actor: RiderUser, db: DB) -> list[OfferDetails]:
    """Only the invited rider can preview both route points, distance, weight and deadline."""
    service.check_rider(id, actor)
    return await db.transaction(lambda s: repository.details(s, id))


@router.post("/{id}/offers/{offerId}/accept", summary="Accept a delivery offer")
async def accept(id: UUID, offerId: UUID, actor: RiderUser, db: DB, request: Request) -> Response:
    """
    The offered rider must accept within 30 seconds of dispatch and still have a fresh location.
    Send no body. A successful retry returns the same `order_id`. An expired or replaced offer
    returns 409.

    Assignment does not advance the kitchen stage. Pickup requires READY.
    """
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


@router.post("/{id}/offers/{offerId}/decline", summary="Decline a delivery offer")
async def decline(id: UUID, offerId: UUID, actor: RiderUser, db: DB, request: Request) -> Response:
    """
    The offered rider sends no body. Declining releases the reservation and queues another
    match. A closed offer returns 409.
    """
    service.check_rider(id, actor)
    uid, attempt = await respond(db, offerId, OfferStatus.DECLINED, actor)
    if attempt is not None:
        await queue.enqueue(request.app.state.redis, uid, attempt)
    return Response(order_id=uid)
