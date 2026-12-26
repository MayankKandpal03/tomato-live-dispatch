# ADDED: Activation receipts survive later term renewals.
from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = (CheckConstraint("expires_at > starts_at", name="ordered_membership"),)
    customer_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Activation(Base):
    __tablename__ = "activations"
    customer_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    price: Mapped[int] = mapped_column(server_default="0")
    key: Mapped[str] = mapped_column(primary_key=True)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
