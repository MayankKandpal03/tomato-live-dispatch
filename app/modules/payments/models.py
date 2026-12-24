# ADDED: A second successful charge needs a separate refund reference.
from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.modules.orders.models import Instant, Money


class WebhookEvent(Base):
    __tablename__ = "webhook_events"
    event_id: Mapped[str] = mapped_column(primary_key=True)
    signature_hash: Mapped[str] = mapped_column(unique=True)
    type: Mapped[str]
    payload: Mapped[dict[str, object]] = mapped_column(JSONB)
    order_id: Mapped[UUID] = mapped_column(
        ForeignKey("orders.id", deferrable=True, initially="DEFERRED"), index=True
    )
    amount: Mapped[Money]
    outcome: Mapped[str]
    received_at: Mapped[Instant]


class Refund(Base):
    __tablename__ = "mock_refunds"
    __table_args__ = (CheckConstraint("amount >= 0", name="valid_refund"),)
    event_id: Mapped[str] = mapped_column(ForeignKey("webhook_events.event_id"), primary_key=True)
    amount: Mapped[Money]
    completed_at: Mapped[Instant | None] = mapped_column(index=True)
