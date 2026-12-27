"""Use the committed batch sequence, or the shortest legal path for independent trips."""

from itertools import pairwise, permutations
from math import ceil
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from app.core.config import Settings
from app.core.geo import distance_m
from app.modules.auth.schemas import Point
from app.modules.dispatch.routing import drop, pickup
from app.modules.orders.models import Order, Status


class Stop(BaseModel):
    order_id: UUID
    kind: Literal["pickup", "drop"]
    point: Point
    address: str | None
    distance_m: int = 0
    eta_seconds: int = 0


def itinerary(
    orders: list[Order], start: Point | None, first_pickup: UUID | None, settings: Settings
) -> list[Stop]:
    if not orders:
        return []
    orders = sorted(orders, key=lambda o: o.id)
    pending = [o for o in orders if o.status != Status.PICKED_UP]
    pending.sort(key=lambda o: o.id != first_pickup)
    pickups = [
        Stop(order_id=o.id, kind="pickup", point=pickup(o), address=o.pickup_address)
        for o in pending
    ]
    drops = [
        Stop(order_id=o.id, kind="drop", point=drop(o), address=o.address)
        for o in sorted(orders, key=lambda o: o.batch_last)
    ]
    stops = pickups + drops
    origin = start or (pickups[0].point if pickups else pickup(orders[0]))
    if len(orders) == 2 and not any(o.batched_with for o in orders):
        # Two slots give at most 24 permutations. Each pickup must precede its own drop.
        def length(path: tuple[Stop, ...]) -> float:
            waiting = {o.id for o in pending}
            for stop in path:
                if stop.kind == "drop" and stop.order_id in waiting:
                    return float("inf")
                waiting.discard(stop.order_id)
            points = [origin, *(s.point for s in path)]
            return sum(distance_m(a, b) for a, b in pairwise(points))

        stops = list(min(permutations(stops), key=length))

    seconds = float(settings.first_mile_seconds) if not start and pickups else 0.0
    metres = 0.0
    pickup_before_drop = False
    for stop in stops:
        leg = distance_m(origin, stop.point)
        seconds += leg * settings.road_factor * 3.6 / settings.speed_kmph
        metres += leg
        stop.distance_m = ceil(metres)
        # FIXED: A pickup later in the route cannot delay arrival at this stop.
        arrival = seconds
        if stop.kind == "pickup":
            pickup_before_drop = True
            seconds += settings.pickup_wait_seconds
        else:
            seconds += settings.handover_seconds
            if pickup_before_drop:
                arrival = seconds
        stop.eta_seconds = max(30, ceil(arrival))
        origin = stop.point
    return stops
