# ADDED: Keep the restaurant promise fixed while recalculating live arrival estimates.
from datetime import datetime
from math import ceil

from app.core.config import Settings
from app.core.geo import distance_m
from app.modules.auth.schemas import Point
from app.modules.orders.models import Status
from app.modules.orders.schemas import OrderView


def eta(
    order: OrderView,
    now: datetime,
    settings: Settings,
    position: Point | None = None,
    prior_drop: Point | None = None,
) -> int | None:
    if order.status in (Status.CANCELLED, Status.DELIVERED):
        return None

    def travel(a: Point, b: Point) -> float:
        return distance_m(a, b) * settings.road_factor * 3.6 / settings.speed_kmph

    extra = order.stops_before_you * settings.handover_seconds

    def remaining(origin: Point) -> float:
        if prior_drop and order.stops_before_you:
            return travel(origin, prior_drop) + travel(prior_drop, order.drop)
        return travel(origin, order.drop)

    if order.status == Status.PICKED_UP:
        return max(30, ceil(remaining(position or order.pickup))) + extra
    wait: float = settings.dispatch_buffer_seconds + settings.first_mile_seconds
    if order.status in (Status.PLACED, Status.ACCEPTED):
        elapsed = (now - (order.accepted_at or order.created_at)).total_seconds()
        wait = max(wait, order.prep_minutes * 60 - elapsed)
    elif order.rider_id:
        wait = (
            travel(position, order.pickup) if position else settings.first_mile_seconds
        ) + settings.pickup_wait_seconds
    return max(30, ceil(wait + remaining(order.pickup) + settings.handover_seconds)) + extra
