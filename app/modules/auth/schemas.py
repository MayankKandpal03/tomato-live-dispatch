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
Capacity = Annotated[int, Field(ge=1, le=2, strict=True)]
Name = Annotated[StoredText, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class Point(RequestBody):
    lat: Latitude
    lng: Longitude


Address = Annotated[
    StoredText, StringConstraints(strip_whitespace=True, min_length=6, max_length=500)
]


class DeliveryAddress(Point):
    address: Address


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
                    "address": "12 Market Road, New Delhi",
                    "phone": "9876543210",
                    "age": 24,
                    "home_lat": 28.61,
                    "home_lng": 77.2,
                    "email": "customer@example.com",
                    "password": "replace-with-your-password",
                }
            ]
        }
    )

    name: Name
    role: Literal[Role.CUSTOMER, Role.RESTAURANT, Role.RIDER]
    password: str = Field(min_length=8, max_length=256, repr=False)
    phone: str = Field(pattern=r"^\+?[0-9]{7,15}$")
    age: int | None = Field(None, ge=1, le=120, strict=True)
    address: Address | None = None
    vehicle: Name | None = None
    max_load_g: int | None = Field(None, gt=0, le=1000000, strict=True)
    owner_name: Name | None = None
    description: (
        Annotated[
            StoredText, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
        ]
        | None
    ) = None
    cuisine: Name | None = None
    opens_at: str | None = Field(None, pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    closes_at: str | None = Field(None, pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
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
        fields = {
            Role.RESTAURANT: {
                "lat",
                "lng",
                "avg_prep_minutes",
                "owner_name",
                "description",
                "cuisine",
                "opens_at",
                "closes_at",
            },
            Role.CUSTOMER: {"home_lat", "home_lng"},
            Role.RIDER: {"capacity", "max_load_g", "vehicle"},
        }
        if self.role != Role.RIDER and not self.address:
            raise ValueError("Supply a complete address")
        if self.role != Role.RESTAURANT and not self.age:
            raise ValueError("Supply your age")
        if (self.role == Role.RIDER and self.address) or (
            self.role == Role.RESTAURANT and self.age
        ):
            raise ValueError("Unexpected fields for this role")
        if any(getattr(self, key) is None for key in fields[self.role]):
            raise ValueError("Complete your profile and confirm the location if required")
        if any(self.model_fields_set & keys for role, keys in fields.items() if role != self.role):
            raise ValueError("Unexpected fields for this role")
        return self


class Registered(BaseModel):
    id: UUID
    role: Role


class PublicUser(Registered):
    address: str | None = None
    home: Point | None = None
    max_load_g: int | None = None
    load_g: int | None = None
    active_orders: int | None = None
    reserved_slots: int | None = None
    name: str
    email: str | None


class Actor(Registered):
    expires_at: datetime


class Token(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = Field(default="bearer")
    expires_in: int
