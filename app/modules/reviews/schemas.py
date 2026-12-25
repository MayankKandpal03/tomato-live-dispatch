# ADDED: A target ID is optional and can only confirm the actual delivery party.
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.core.middleware import RequestBody, StoredText


class Feedback(RequestBody):
    kind: Literal["restaurant", "rider"]
    target_id: UUID | None = None
    stars: int = Field(ge=1, le=5, strict=True)
    comment: (
        Annotated[StoredText, StringConstraints(strip_whitespace=True, max_length=500)] | None
    ) = None


class ReviewView(Feedback):
    model_config = ConfigDict(from_attributes=True)
    order_id: UUID
    created_at: datetime


class Rating(BaseModel):
    count: int
    average: float | None
