# ADDED: Store classifications without questions, prompts or customer details.
from datetime import date
from uuid import UUID

from sqlalchemy import ForeignKey
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.modules.orders.models import Instant


class DelayReport(Base):
    __tablename__ = "delay_reports"
    order_id: Mapped[UUID] = mapped_column(ForeignKey("orders.id"), primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    reason: Mapped[str] = mapped_column(primary_key=True)
    evidence: Mapped[list[str]] = mapped_column(JSONB)
    checked_at: Mapped[Instant]


class DailyUsage(Base):
    __tablename__ = "ai_budget"
    day: Mapped[date] = mapped_column(primary_key=True)
    reserved: Mapped[int]
