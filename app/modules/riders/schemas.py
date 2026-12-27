# ADDED: Device timestamps order samples while server time determines presence.
from datetime import datetime
from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.modules.auth.schemas import Point


class Ping(Point):
    model_config = ConfigDict(json_schema_extra={"examples": [{"lat": 28.61, "lng": 77.2}]})

    ts: float | None = Field(
        default=None, ge=0, lt=253402300800000, strict=True, allow_inf_nan=False
    )

    # ADDED: Preserve the order of two fixes received in the same second.
    @field_validator("ts")
    @classmethod
    def seconds(cls, value: float | None) -> float | None:
        return value / 1000 if value is not None and value > 253402300799 else value

    @model_validator(mode="after")
    def check_coordinates(self) -> Self:
        if self.lat == self.lng == 0:
            raise ValueError("Supply a valid GPS point")
        return self


class Position(BaseModel):
    point: Point
    observed_at: datetime
    seen_at: datetime | None

    def fresh(self, now: datetime, seconds: int) -> bool:
        return (
            self.seen_at is not None
            and (now - min(self.seen_at, self.observed_at)).total_seconds() < seconds
        )


class Nearby(BaseModel):
    rider_id: UUID
    metres: float
    point: Point
