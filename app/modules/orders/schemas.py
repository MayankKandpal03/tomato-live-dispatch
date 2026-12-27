# ADDED: Alias normalization happens before idempotency hashing.
from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from app.core.middleware import RequestBody, StoredText
from app.modules.auth.schemas import Name, Point
from app.modules.orders.models import PaymentStatus, Status

MAX_MONEY = 2**63 - 1
Amount = Annotated[int, Field(ge=0, le=MAX_MONEY, strict=True)]


Quantity = Annotated[
    int, Field(ge=1, le=99, strict=True, validation_alias=AliasChoices("quantity", "qty"))
]


class Selection(RequestBody):
    # A mistyped price must not silently fall back to an ID-only order.
    model_config = ConfigDict(extra="forbid")
    dish_id: UUID
    quantity: Quantity


class Item(RequestBody):
    dish_id: UUID | None = None
    name: Name
    quantity: Quantity
    price: Amount = Field(validation_alias=AliasChoices("price", "unit_price"))


class OrderInput(RequestBody):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "restaurant_id": "4f8cafa6-4425-457c-953c-46e981760635",
                    "items": [
                        {
                            "dish_id": "06bebee5-0449-4268-9f4d-fe073ffbefa4",
                            "name": "Roll",
                            "price": 18000,
                            "quantity": 2,
                        }
                    ],
                    "drop": {"lat": 28.62, "lng": 77.21},
                }
            ]
        }
    )

    restaurant_id: UUID
    items: list[Item | Selection] = Field(min_length=1, max_length=50)
    drop: Point | None = Field(
        None, validation_alias=AliasChoices("drop", "drop_location", "delivery_location")
    )
    note: StoredText | None = Field(None, max_length=500)
    address: StoredText | None = Field(None, max_length=500)
    expected_total: Amount | None = None


class Quote(BaseModel):
    load_g: int = 0
    subtotal: int
    distance_m: int
    plan: str
    pricing_version: int
    waived_amount: int
    delivery_fee: int
    total: int


class OrderView(Quote):
    id: UUID
    status: Status
    payment_status: PaymentStatus
    customer_id: UUID
    restaurant_id: UUID
    rider_id: UUID | None = None
    items: list[Item]
    pickup: Point
    drop: Point
    currency: str
    note: str | None = None
    address: str | None = None
    pickup_address: str | None = None
    remaining_m: int | None = None
    otp_ready: bool = False
    payment_expires_at: datetime | None = None
    batched: bool = False
    stops_before_you: int = 0
    pickups_before_you: int = 0
    prep_minutes: int
    version: int
    eta_seconds: int | None = None
    eta_at: datetime | None = None
    stale: bool = False
    promised_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    paid_at: datetime | None = None
    accepted_at: datetime | None = None
    ready_at: datetime | None = None
    assigned_at: datetime | None = None
    picked_up_at: datetime | None = None
    delivered_at: datetime | None = None
    cancelled_at: datetime | None = None
    cancel_reason: str | None = None


class OrderPage(BaseModel):
    items: list[OrderView]
    next_cursor: str | None


class StatusInput(RequestBody):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {"status": "ACCEPTED"},
                {"status": "READY"},
                {"status": "PICKED_UP"},
                {"status": "DELIVERED"},
                {"status": "DELIVERED", "otp": "482610"},
                {"status": "CANCELLED"},
            ]
        }
    )

    status: Status
    otp: str | None = Field(None, pattern=r"^[0-9]{6}$", repr=False)
    reason: StoredText | None = Field(None, max_length=500)


class CancellationPolicy(BaseModel):
    allowed: bool
    reason: str | None
    fee: int = 0
    refundable_amount: int
    policy_version: int = 1
