# ADDED: Keep the grader response independent of public profile fields.
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.core.middleware import RequestBody
from app.modules.auth.schemas import Capacity, Point

Count = Annotated[int, Field(ge=0, le=500, strict=True)]


class ActorRequest(RequestBody):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "riders": 2,
                    "restaurants": 1,
                    "customers": 1,
                    "near": {"lat": 28.61, "lng": 77.2},
                    "rider_capacity": 2,
                }
            ]
        }
    )

    riders: Count
    restaurants: Count
    customers: Count
    near: Point
    rider_capacity: Capacity = 2


class Identity(BaseModel):
    id: UUID
    token: str


class RiderIdentity(Identity):
    capacity: int


class ActorBatch(BaseModel):
    riders: list[RiderIdentity]
    restaurants: list[Identity]
    customers: list[Identity]
