# ADDED: Billing and the original create response remain immutable after checkout.
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, DateTime, Enum, ForeignKey, Index, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

Instant = Annotated[datetime, mapped_column(DateTime(timezone=True))]
Money = Annotated[int, mapped_column(BigInteger)]


class Status(StrEnum):
    PLACED = "PLACED"
    ACCEPTED = "ACCEPTED"
    READY = "READY"
    PICKED_UP = "PICKED_UP"
    DELIVERED = "DELIVERED"
    CANCELLED = "CANCELLED"


class PaymentStatus(StrEnum):
    PENDING = "PENDING"
    PAID = "PAID"
    REFUND_PENDING = "REFUND_PENDING"
    REFUNDED = "REFUNDED"


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint(
            "subtotal >= 0 AND delivery_fee >= 0 AND waived_amount >= 0 AND "
            "distance_m >= 0 AND total = subtotal + delivery_fee",
            name="order_bill",
        ),
        Index("customer_orders", "customer_id", "created_at", "id"),
        Index("kitchen_orders", "restaurant_id", "status"),
        Index(
            "rider_orders",
            "rider_id",
            postgresql_where=text(
                "status IN ('PLACED','ACCEPTED','READY','PICKED_UP') AND rider_id IS NOT NULL"
            ),
        ),
        Index(
            "due_dispatch",
            "next_dispatch_at",
            postgresql_where=text("next_dispatch_at IS NOT NULL AND rider_id IS NULL"),
        ),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    customer_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    restaurant_id: Mapped[UUID] = mapped_column(ForeignKey("restaurants.id"))
    rider_id: Mapped[UUID | None] = mapped_column(ForeignKey("riders.id"))
    status: Mapped[Status] = mapped_column(Enum(Status, native_enum=False, create_constraint=True))
    payment_status: Mapped[PaymentStatus] = mapped_column(
        Enum(PaymentStatus, native_enum=False, create_constraint=True)
    )
    sandbox_id: Mapped[UUID | None]
    load_g: Mapped[int] = mapped_column(server_default="0")
    pickup_address: Mapped[str | None]
    items: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    subtotal: Mapped[Money]
    delivery_fee: Mapped[Money]
    waived_amount: Mapped[Money]
    total: Mapped[Money]
    currency: Mapped[str] = mapped_column(server_default="INR")
    distance_m: Mapped[int]
    plan: Mapped[str]
    pricing_version: Mapped[int]
    pickup_lat: Mapped[float]
    pickup_lng: Mapped[float]
    drop_lat: Mapped[float]
    drop_lng: Mapped[float]
    note: Mapped[str | None]
    address: Mapped[str | None]
    prep_minutes: Mapped[int]
    version: Mapped[int] = mapped_column(server_default="1")
    dispatch_attempts: Mapped[int] = mapped_column(server_default="0")
    next_dispatch_at: Mapped[Instant | None]
    promised_at: Mapped[Instant | None]
    created_at: Mapped[Instant]
    updated_at: Mapped[Instant]
    paid_at: Mapped[Instant | None]
    accepted_at: Mapped[Instant | None]
    ready_at: Mapped[Instant | None]
    assigned_at: Mapped[Instant | None]
    picked_up_at: Mapped[Instant | None]
    delivered_at: Mapped[Instant | None]
    cancelled_at: Mapped[Instant | None]
    cancelled_by: Mapped[str | None]
    cancel_reason: Mapped[str | None]
    cancellation_version: Mapped[int | None]
    cancellation_fee: Mapped[Money | None]
    refundable_amount: Mapped[Money | None]
    batched_with: Mapped[UUID | None]
    batch_last: Mapped[bool] = mapped_column(server_default="false")


class OrderEvent(Base):
    __tablename__ = "order_events"
    __table_args__ = (
        Index("event_order", "order_id", "id"),
        Index("event_unpublished", "id", postgresql_where=text("published_at IS NULL")),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    order_id: Mapped[UUID] = mapped_column(ForeignKey("orders.id"))
    type: Mapped[str]
    actor_id: Mapped[UUID | None]
    actor_role: Mapped[str]
    data: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[Instant]
    published_at: Mapped[Instant | None]


class OrderKey(Base):
    __tablename__ = "idempotency_keys"
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    key: Mapped[str] = mapped_column(primary_key=True)
    request_hash: Mapped[str]
    order_id: Mapped[UUID | None] = mapped_column(ForeignKey("orders.id"))
    response: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    expires_at: Mapped[Instant] = mapped_column(index=True)
