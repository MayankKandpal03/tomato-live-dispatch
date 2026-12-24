# ADDED: Factual fields always come from the authorized order.
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, StringConstraints

from app.core.middleware import RequestBody
from app.modules.auth.schemas import Point
from app.modules.orders.models import Status


class Question(RequestBody):
    question: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)
    ]
    order_id: UUID | None = None


class Answer(BaseModel):
    order_id: UUID | None = None
    other_order_ids: list[UUID] = []
    status: Status | None = None
    eta_seconds: int | None = None
    rider: Point | None = None
    answer: str
    delay_reason: str | None = None
    grounded: bool = True
    fallback: bool = True
    tools_used: list[str] = []


class Delay(BaseModel):
    order_id: UUID
    reason: str
    evidence: list[str]


class Summary(BaseModel):
    counts: dict[str, int]
    examples: list[Delay]
