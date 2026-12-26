# ADDED: Profile IDs are also the subject in the signed access token.
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, Enum, ForeignKey, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

EVALUATION = UUID(int=0)


class Role(StrEnum):
    CUSTOMER = "customer"
    RESTAURANT = "restaurant"
    RIDER = "rider"
    ADMIN = "admin"


class User(Base):
    __tablename__ = "users"

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    role: Mapped[Role] = mapped_column(
        Enum(
            Role,
            values_callable=lambda roles: [role.value for role in roles],
            native_enum=False,
            create_constraint=True,
        )
    )
    email: Mapped[str | None] = mapped_column(unique=True)
    password_hash: Mapped[str | None]
    name: Mapped[str]
    phone: Mapped[str | None]
    age: Mapped[int | None]
    address: Mapped[str | None]
    vehicle: Mapped[str | None]
    sandbox_id: Mapped[UUID | None]
    home_lat: Mapped[float | None]
    home_lng: Mapped[float | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Restaurant(Base):
    __tablename__ = "restaurants"

    id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    name: Mapped[str]
    lat: Mapped[float]
    lng: Mapped[float]
    owner_name: Mapped[str | None]
    description: Mapped[str | None]
    cuisine: Mapped[str | None]
    opens_at: Mapped[str | None]
    closes_at: Mapped[str | None]
    avg_prep_minutes: Mapped[int] = mapped_column(server_default="15")
    is_open: Mapped[bool] = mapped_column(server_default="true")


class Rider(Base):
    __tablename__ = "riders"
    __table_args__ = (
        CheckConstraint("capacity BETWEEN 1 AND 2", name="rider_capacity"),
        CheckConstraint(
            "load_g >= 0 AND load_g <= max_load_g AND max_load_g > 0", name="rider_weight"
        ),
        CheckConstraint(
            "active_orders >= 0 AND reserved_slots >= 0 AND "
            "active_orders + reserved_slots <= capacity",
            name="rider_load",
        ),
    )

    id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    capacity: Mapped[int] = mapped_column(server_default="2")
    sandbox_id: Mapped[UUID | None]
    max_load_g: Mapped[int] = mapped_column(server_default="15000")
    load_g: Mapped[int] = mapped_column(server_default="0")
    active_orders: Mapped[int] = mapped_column(server_default="0")
    reserved_slots: Mapped[int] = mapped_column(server_default="0")
    is_active: Mapped[bool] = mapped_column(server_default="true")
