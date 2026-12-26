# ADDED: Keep the restaurant promise fixed while recalculating live arrival estimates.
from datetime import datetime
from math import ceil
from uuid import UUID

from app.core.config import Settings
from app.core.geo import distance_m
from app.modules.auth.schemas import Point
from app.modules.dispatch.routing import drop, pickup
from app.modules.orders.models import Order, Status
from app.modules.orders.schemas import OrderView


def eta(
    order: OrderView,
    now: datetime,
    settings: Settings,
    position: Point | None = None,
    partner: Order | None = None,
    first_pickup: UUID | None = None,
) -> int | None:
    if order.status in (Status.CANCELLED, Status.DELIVERED):
        return None

    def travel(a: Point, b: Point) -> float:
        return distance_m(a, b) * settings.road_factor * 3.6 / settings.speed_kmph

    # FIXED: Each viewer sees only their own destination and remaining time.
    if partner and order.batched:
        pickups = []
        if order.status != Status.PICKED_UP:
            pickups.append(order.pickup)
        if partner.status != Status.PICKED_UP:
            pickups.append(pickup(partner))
        if first_pickup == partner.id:
            pickups.reverse()
        origin = position or (pickups[0] if pickups else order.pickup)
        seconds = 0.0 if position or not pickups else float(settings.first_mile_seconds)
        for trip in (order, partner):
            if trip.status in (Status.PLACED, Status.ACCEPTED):
                seconds = max(
                    seconds,
                    trip.prep_minutes * 60
                    - (now - (trip.accepted_at or trip.created_at)).total_seconds(),
                )
        for stop in pickups:
            seconds += travel(origin, stop) + settings.pickup_wait_seconds
            origin = stop
        if order.stops_before_you:
            seconds += travel(origin, drop(partner)) + settings.handover_seconds
            origin = drop(partner)
        if pickups:
            seconds += settings.handover_seconds
        return max(30, ceil(seconds + travel(origin, order.drop)))

    if order.status == Status.PICKED_UP:
        return max(30, ceil(travel(position or order.pickup, order.drop)))
    wait: float = settings.dispatch_buffer_seconds + settings.first_mile_seconds
    if order.status in (Status.PLACED, Status.ACCEPTED):
        elapsed = (now - (order.accepted_at or order.created_at)).total_seconds()
        if order.rider_id and position:
            wait = travel(position, order.pickup) + settings.pickup_wait_seconds
        wait = max(wait, order.prep_minutes * 60 - elapsed)
    elif order.rider_id:
        wait = (
            travel(position, order.pickup) if position else settings.first_mile_seconds
        ) + settings.pickup_wait_seconds
    return max(30, ceil(wait + travel(order.pickup, order.drop) + settings.handover_seconds))
