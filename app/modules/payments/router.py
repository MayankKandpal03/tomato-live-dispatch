# ADDED: Parse JSON only after authenticating the unchanged request body.
from typing import Annotated

from fastapi import APIRouter, Header, Request
from prometheus_client import Counter
from pydantic import ValidationError

from app.core.errors import AppError
from app.modules.auth.deps import DB
from app.modules.payments import service
from app.modules.payments.schemas import Charge, Event
from app.modules.payments.signature import verify

router = APIRouter(prefix="/api/payments", tags=["Payments"])
outcomes = Counter("payment_events", "Verified payment outcomes", ["outcome"])


@router.post(
    "/webhook",
    summary="Verify a payment event",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": {
                        "type": "object",
                        "required": ["id", "type", "data"],
                        "properties": {
                            "id": Event.model_json_schema()["properties"]["id"],
                            "type": {
                                "type": "string",
                                "enum": ["payment.succeeded", "payment.failed"],
                            },
                            "data": Charge.model_json_schema(),
                        },
                    },
                    "example": {
                        "id": "evt_1",
                        "type": "payment.succeeded",
                        "data": {
                            "order_id": "ea257914-d064-45b3-986f-18bd7d9ba437",
                            "amount": 36000,
                        },
                    },
                }
            },
        }
    },
)
async def webhook(
    request: Request, db: DB, x_signature: Annotated[str, Header(alias="X-Signature")]
) -> dict[str, bool]:
    """
    Authenticate with `X-Signature: t=<unix seconds>,v1=<hex>`. Compute HMAC-SHA256 with the
    provider secret over the timestamp, a dot and the exact request bytes. Use `data.amount`
    equal to the order total in paise.

    The default time tolerance is 300 seconds. Invalid signatures return 401 and repeated event
    IDs return 409 by default. Payment commits stock. READY queues dispatch.
    A signed payment.failed event with the same order and amount releases a pending hold.
    """
    state = request.app.state
    settings = state.settings
    now = state.clock.now()
    raw = await request.body()
    header = x_signature if len(request.headers.getlist("x-signature")) == 1 else ""
    digest = verify(
        raw,
        header,
        settings.webhook_secret.get_secret_value(),
        int(now.timestamp()),
        settings.webhook_tolerance_seconds,
    )
    try:
        event = Event.model_validate_json(raw)
        if event.type not in ("payment.succeeded", "payment.failed"):
            return {"ignored": True}
        charge = Charge.model_validate(event.data)
    except ValidationError:
        raise AppError("VALIDATION_ERROR", 422, "Invalid payment event") from None
    result = await service.apply(
        db, event.id, digest, charge, now, settings, failed=event.type == "payment.failed"
    )
    outcomes.labels(result).inc()
    if result == "DUPLICATE":
        if settings.webhook_duplicate_status == 409:
            raise AppError("WEBHOOK_REPLAYED", 409, "Event already received")
        return {"duplicate": True}
    return {"received": True}
