# ADDED: State errors and ownership errors have different wire codes.
from app.core.errors import AppError
from app.modules.auth.models import Role
from app.modules.auth.schemas import Actor
from app.modules.orders.models import Order, PaymentStatus, Status

NEXT = {
    Status.PLACED: {Status.ACCEPTED: Role.RESTAURANT, Status.CANCELLED: Role.CUSTOMER},
    Status.ACCEPTED: {Status.READY: Role.RESTAURANT, Status.CANCELLED: Role.RESTAURANT},
    Status.READY: {Status.PICKED_UP: Role.RIDER, Status.CANCELLED: Role.RESTAURANT},
    Status.PICKED_UP: {Status.DELIVERED: Role.RIDER},
}


def visible(order: Order, actor: Actor) -> bool:
    if (
        actor.role == Role.RESTAURANT
        and order.load_g
        and order.payment_status == PaymentStatus.PENDING
    ):
        return False
    if actor.role == Role.ADMIN:
        return True
    return (
        actor.id
        == {
            Role.CUSTOMER: order.customer_id,
            Role.RESTAURANT: order.restaurant_id,
            Role.RIDER: order.rider_id,
        }[actor.role]
    )


def authorize(order: Order, target: Status, actor: Actor | None) -> None:
    # FIXED: Only participants may see the current stage in a transition error.
    if actor is not None and not visible(order, actor):
        raise AppError("FORBIDDEN", 403, "Access denied")
    role = NEXT.get(order.status, {}).get(target)
    if role is None or (role == Role.RIDER and not order.rider_id):
        raise AppError(
            "ILLEGAL_TRANSITION", 409, "Illegal order transition", {"current": order.status}
        )
    if actor is None:
        if (
            order.status == Status.PLACED
            and target == Status.CANCELLED
            and order.payment_status == PaymentStatus.PENDING
        ):
            return
        raise AppError("FORBIDDEN", 403, "System transition denied")
    allowed = {role, Role.ADMIN}
    if target == Status.CANCELLED:
        allowed.add(Role.RESTAURANT)
    if actor.role not in allowed:
        raise AppError("FORBIDDEN", 403, "Access denied")
    if target == Status.ACCEPTED and order.payment_status != PaymentStatus.PAID:
        raise AppError("PAYMENT_REQUIRED", 409, "Waiting for payment")
