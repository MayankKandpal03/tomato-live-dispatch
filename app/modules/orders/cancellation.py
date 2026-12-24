# ADDED: A preview and the locked transition use the same authorization.
from app.core.errors import AppError
from app.modules.auth.schemas import Actor
from app.modules.orders.models import Order, PaymentStatus, Status
from app.modules.orders.schemas import CancellationPolicy
from app.modules.orders.state_machine import authorize


def policy(order: Order, actor: Actor | None) -> CancellationPolicy:
    try:
        authorize(order, Status.CANCELLED, actor)
    except AppError as exc:
        return CancellationPolicy(allowed=False, reason=exc.code, refundable_amount=0)
    refund = order.total if order.payment_status == PaymentStatus.PAID else 0
    return CancellationPolicy(allowed=True, reason=None, refundable_amount=refund)
