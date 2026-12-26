# ADDED: Coordinates use Redis GEO's supported range.
from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.core.middleware import RequestBody, StoredText
from app.modules.auth.models import Role

Latitude = Annotated[float, Field(ge=-85.05, le=85.05, allow_inf_nan=False, strict=True)]
Longitude = Annotated[float, Field(ge=-180, le=180, allow_inf_nan=False, strict=True)]
Capacity = Annotated[int, Field(ge=1, le=5, strict=True)]
Name = Annotated[StoredText, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class Point(RequestBody):
    lat: Latitude
    lng: Longitude


class Login(RequestBody):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {"email": "customer@example.com", "password": "replace-with-your-password"}
            ]
        }
    )

    email: EmailStr
    password: str = Field(min_length=1, max_length=256, repr=False)

    @field_validator("email")
    @classmethod
    def normalize(cls, value: str) -> str:
        return value.lower()


class Register(Login):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "role": "customer",
                    "name": "Demo customer",
                    "email": "customer@example.com",
                    "password": "replace-with-your-password",
                }
            ]
        }
    )

    name: Name
    role: Literal[Role.CUSTOMER, Role.RESTAURANT, Role.RIDER]
    password: str = Field(min_length=8, max_length=256, repr=False)
    home_lat: Latitude | None = None
    home_lng: Longitude | None = None
    lat: Latitude | None = None
    lng: Longitude | None = None
    avg_prep_minutes: int = Field(default=15, gt=0, le=2**31 - 1, strict=True)
    capacity: Capacity = 2

    @model_validator(mode="after")
    def check_profile(self) -> Self:
        if not self.password.strip():
            raise ValueError("A password is required")
        if self.role == Role.RESTAURANT and (self.lat is None or self.lng is None):
            raise ValueError("Supply the restaurant location")
        if (self.home_lat is None) != (self.home_lng is None):
            raise ValueError("Supply both home coordinates")
        fields = {
            Role.RESTAURANT: {"lat", "lng", "avg_prep_minutes"},
            Role.CUSTOMER: {"home_lat", "home_lng"},
            Role.RIDER: {"capacity"},
        }
        if any(self.model_fields_set & keys for role, keys in fields.items() if role != self.role):
            raise ValueError("Unexpected fields for this role")
        return self


class Registered(BaseModel):
    id: UUID
    role: Role


class PublicUser(Registered):
    name: str
    email: str | None


class Actor(Registered):
    expires_at: datetime


class Token(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = Field(default="bearer")
    expires_in: int
