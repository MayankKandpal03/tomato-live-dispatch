# ADDED: Keep the grader response independent of public profile fields.
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, Field

from app.core.middleware import RequestBody
from app.modules.auth.schemas import Capacity, Point

Count = Annotated[int, Field(ge=0, le=500, strict=True)]


class ActorRequest(RequestBody):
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
