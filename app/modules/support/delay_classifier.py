# ADDED: Keep the full ordered evidence. The first match is the primary reason.
from datetime import datetime, timedelta

from app.core.config import Settings
from app.modules.orders.models import Order, Status


def classify(
    order: Order,
    now: datetime,
    settings: Settings,
    failed: int,
    metres: float,
    offline: bool,
    detour: bool,
    no_rider: bool = False,
) -> list[str]:
    if (
        order.status in (Status.DELIVERED, Status.CANCELLED)
        or not order.promised_at
        or now <= order.promised_at + timedelta(minutes=5)
    ):
        return []
    reasons = []
    if order.accepted_at and (order.ready_at or now) - order.accepted_at > timedelta(
        minutes=order.prep_minutes + 5
    ):
        reasons.append("RESTAURANT_SLOW")
    if (
        order.status == Status.READY
        and not order.rider_id
        and (no_rider or (order.ready_at and (now - order.ready_at).total_seconds() >= 60))
    ):
        reasons.append("NO_RIDER_AVAILABLE")
    if failed >= 2:
        reasons.append("OFFERS_TIMING_OUT")
    start = order.picked_up_at or order.assigned_at
    distance = order.distance_m if order.picked_up_at else metres
    expected = distance * settings.road_factor * 3.6 / settings.speed_kmph
    if start and (now - start).total_seconds() > expected * 1.5 + 180:
        reasons.append("LONG_TRANSIT" if order.picked_up_at else "RIDER_SLOW_TO_RESTAURANT")
    if order.rider_id and offline:
        reasons.append("RIDER_OFFLINE")
    if detour:
        reasons.append("BATCH_DETOUR")
    # FIXED: Historical payment latency must not displace a current delay.
    if order.paid_at and (order.paid_at - order.created_at).total_seconds() > 180:
        reasons.append("PAYMENT_DELAY")
    return reasons or ["UNKNOWN"]
