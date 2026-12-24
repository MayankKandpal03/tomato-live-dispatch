# ADDED: Completed attempts remain queryable when a new offer replaces them.
from enum import StrEnum
from uuid import UUID

from sqlalchemy import Enum, ForeignKey, Index, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.modules.orders.models import Instant


class OfferStatus(StrEnum):
    PENDING = "PENDING"
    ACCEPTED = "ACCEPTED"
    DECLINED = "DECLINED"
    EXPIRED = "EXPIRED"
    CANCELLED = "CANCELLED"
    REPLACED = "REPLACED"


pending = text("status='PENDING'")


class Offer(Base):
    __tablename__ = "offers"
    __table_args__ = (
        Index("one_pending", "order_id", unique=True, postgresql_where=pending),
        Index("one_accepted", "order_id", unique=True, postgresql_where=text("status='ACCEPTED'")),
        Index("pending_by_rider", "rider_id", postgresql_where=pending),
        Index("pending_expiry", "expires_at", postgresql_where=pending),
        Index("recent_attempt", "order_id", "rider_id", "responded_at"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    order_id: Mapped[UUID] = mapped_column(ForeignKey("orders.id"))
    rider_id: Mapped[UUID] = mapped_column(ForeignKey("riders.id"))
    status: Mapped[OfferStatus] = mapped_column(
        Enum(OfferStatus, native_enum=False, create_constraint=True)
    )
    partner_id: Mapped[UUID | None] = mapped_column(ForeignKey("orders.id", name="offer_partner"))
    attempt: Mapped[int]
    distance_m: Mapped[float]
    created_at: Mapped[Instant]
    expires_at: Mapped[Instant]
    responded_at: Mapped[Instant | None]
