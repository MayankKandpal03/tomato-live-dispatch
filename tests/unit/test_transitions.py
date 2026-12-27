# ADDED: Exhaust every pair independently of the implementation's transition table.
from datetime import UTC, datetime
from uuid import uuid4

from app.core.errors import AppError
from app.modules.auth.models import Role
from app.modules.auth.schemas import Actor
from app.modules.orders.models import Order, PaymentStatus, Status
from app.modules.orders.state_machine import authorize


def test_all_edges():
    actors = {role: Actor(id=uuid4(), role=role, expires_at=datetime.now(UTC)) for role in Role}
    order = Order(
        customer_id=actors[Role.CUSTOMER].id,
        restaurant_id=actors[Role.RESTAURANT].id,
        rider_id=actors[Role.RIDER].id,
        payment_status=PaymentStatus.PAID,
    )
    restaurants = {
        "PLACED:ACCEPTED",
        "ACCEPTED:READY",
        "PLACED:CANCELLED",
        "ACCEPTED:CANCELLED",
        "READY:CANCELLED",
    }
    riders = {"READY:PICKED_UP", "PICKED_UP:DELIVERED"}
    expected = {
        Role.CUSTOMER: {"PLACED:CANCELLED"},
        Role.RESTAURANT: restaurants,
        Role.RIDER: riders,
        Role.ADMIN: riders | restaurants,
    }
    for role, actor in actors.items():
        allowed = set()
        for source in Status:
            order.status = source
            for target in Status:
                try:
                    authorize(order, target, actor)
                except AppError as error:
                    assert error.http_status in {403, 409}
                else:
                    allowed.add(f"{source}:{target}")
        assert allowed == expected[role]


# ADDED: A later pickup must not add handover time to a delivery already on the way.
def test_later_pickup_does_not_delay_first_arrival(settings):
    from app.modules.auth.schemas import Point
    from app.modules.orders.itinerary import itinerary

    here = Point(lat=28.005, lng=77.2)

    def job(status, pickup, drop):
        return Order(
            id=uuid4(),
            status=status,
            pickup_lat=pickup,
            pickup_lng=77.2,
            drop_lat=drop,
            drop_lng=77.2,
            batch_last=False,
        )

    first = job(Status.PICKED_UP, 28, 28.006)
    second = job(Status.READY, 28.01, 28.012)
    direct = itinerary([first], here, None, settings)[0]
    stops = itinerary([first, second], here, None, settings)
    assert stops[0].order_id == first.id
    assert stops[0].distance_m == direct.distance_m == 112
    assert stops[0].eta_seconds == direct.eta_seconds == 30
    assert stops[1].eta_seconds >= direct.eta_seconds + settings.handover_seconds
