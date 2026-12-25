# ADDED: Only successful payments require charge fields.
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field

from app.core.middleware import StoredText
from app.modules.orders.schemas import Amount


class Event(BaseModel):
    id: StoredText = Field(min_length=1, max_length=255)
    type: str = Field(min_length=1, max_length=100)
    data: Any = None


class Charge(BaseModel):
    amount: Amount
    order_id: UUID
