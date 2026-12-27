from decimal import Decimal
from math import ceil
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.core.middleware import RequestBody, StoredText
from app.modules.auth.schemas import Name


class RestaurantInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    name: str
    lat: float
    lng: float
    avg_prep_minutes: int
    is_open: bool
    address: str | None = None
    description: str | None
    cuisine: str | None
    opens_at: str | None
    closes_at: str | None
    distance_m: int | None = None
    delivery_fee: int | None = None


class DishUpdate(RequestBody):
    model_config = ConfigDict(extra="forbid")
    name: Name | None = None
    description: StoredText | None = None
    daily_quantity: int | None = Field(None, ge=0, le=100000, strict=True)
    portion_size: float | None = Field(None, gt=0, le=100000, strict=True)
    unit: Literal["g", "kg", "ml", "l", "pieces"] | None = None
    grams_per_piece: int | None = Field(None, gt=0, le=100000, strict=True)
    price: int | None = Field(None, gt=0, le=100000000, strict=True)
    available: bool | None = Field(None, strict=True)

    @model_validator(mode="after")
    def check_changes(self) -> Self:
        if not self.model_fields_set or any(
            getattr(self, key) is None for key in self.model_fields_set - {"grams_per_piece"}
        ):
            raise ValueError("Supply the fields to change")
        return self


class DishInput(RequestBody):
    name: Name
    description: Annotated[
        StoredText, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
    ]
    daily_quantity: int = Field(ge=0, le=100000, strict=True)
    portion_size: float = Field(gt=0, le=100000, strict=True, allow_inf_nan=False)
    unit: Literal["g", "kg", "ml", "l", "pieces"]
    grams_per_piece: int | None = Field(None, gt=0, le=100000, strict=True)
    price: int = Field(gt=0, le=100000000, strict=True)
    available: bool = Field(default=True, strict=True)

    def grams(self) -> int:
        factor = self.grams_per_piece or (1000 if self.unit in ("kg", "l") else 1)
        return ceil(Decimal(str(self.portion_size)) * factor)

    @model_validator(mode="after")
    def check_portion(self) -> Self:
        if self.unit == "pieces":
            if not self.grams_per_piece or not self.portion_size.is_integer():
                raise ValueError("Supply a whole number of pieces and grams per piece")
        elif self.grams_per_piece is not None:
            raise ValueError("Only pieces need grams per piece")
        if self.grams() > 1000000:
            raise ValueError("Portion exceeds maximum transport load")
        return self


class DishView(DishInput):
    id: UUID
    portion_g: int
    remaining: int
    orderable: bool
