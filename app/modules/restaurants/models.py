from datetime import date
from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class Dish(Base):
    __tablename__ = "dishes"
    __table_args__ = (
        UniqueConstraint("restaurant_id", "name_key", name="distinct_dish"),
        CheckConstraint(
            "sold >= 0 AND held >= 0 AND sold + held <= daily_quantity", name="dish_stock"
        ),
        CheckConstraint("price > 0 AND portion_g > 0", name="dish_positive"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    restaurant_id: Mapped[UUID] = mapped_column(ForeignKey("restaurants.id"))
    name: Mapped[str]
    name_key: Mapped[str]
    description: Mapped[str]
    daily_quantity: Mapped[int]
    portion_size: Mapped[float]
    unit: Mapped[str]
    grams_per_piece: Mapped[int | None]
    portion_g: Mapped[int]
    price: Mapped[int]
    available: Mapped[bool]
    stock_day: Mapped[date]
    sold: Mapped[int] = mapped_column(server_default="0")
    held: Mapped[int] = mapped_column(server_default="0")
