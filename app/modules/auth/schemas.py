# ADDED: Coordinates use Redis GEO's supported range.
import re
from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    EmailStr,
    Field,
    ModelWrapValidatorHandler,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from app.core.middleware import RequestBody, StoredText
from app.modules.auth.models import Role

Latitude = Annotated[float, Field(ge=-85.05, le=85.05, allow_inf_nan=False, strict=True)]
Longitude = Annotated[float, Field(ge=-180, le=180, allow_inf_nan=False, strict=True)]
Capacity = Annotated[int, Field(ge=1, le=2, strict=True)]
Name = Annotated[StoredText, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class Point(RequestBody):
    lat: Latitude
    lng: Longitude


# ADDED: Keep one printable snapshot for checkout, even for a structured postal address.
class PostalAddress(RequestBody):
    line1: Name
    area: Name
    landmark: Name | None = None
    city: Name
    state: Name
    pincode: str = Field(pattern=r"^[1-9][0-9]{5}$")


def postal_text(value: object) -> object:
    if not isinstance(value, dict):
        return value
    place = PostalAddress.model_validate(value)
    parts = [place.line1, place.area, place.landmark, place.city, f"{place.state} {place.pincode}"]
    return ", ".join(part for part in parts if part)


Address = Annotated[
    StoredText,
    StringConstraints(strip_whitespace=True, min_length=6, max_length=500),
    BeforeValidator(postal_text),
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


# These messages are safe to show without copying submitted values or third-party errors.
REGISTRATION_HINTS = {
    "name": "Enter a name between 1 and 120 characters.",
    "role": "Choose customer, restaurant or rider.",
    "email": "Enter a valid email address, for example name@example.com.",
    "password": "Use a password of 8 to 256 characters with at least one non-space character.",
    "phone": "Enter a phone number with 7 to 15 digits and an optional leading +.",
    "age": "Enter your age as a whole number between 1 and 120.",
    "address": "Enter a complete address of 6 to 500 characters.",
    "vehicle": "Enter a vehicle or both its type and registration number.",
    "home_lat": "Confirm your delivery location using the map, GPS or valid coordinates.",
    "home_lng": "Confirm your delivery location using the map, GPS or valid coordinates.",
    "lat": "Confirm the restaurant location using the map, GPS or valid coordinates.",
    "lng": "Confirm the restaurant location using the map, GPS or valid coordinates.",
    "opens_at": "Enter the opening time in HH:MM format.",
    "closes_at": "Enter the closing time in HH:MM format.",
    "avg_prep_minutes": "Enter a positive whole number of minutes for preparation.",
    "capacity": "Choose one or two orders per trip.",
    "max_load_g": "Enter a carrying limit between 1 and 1,000,000 grams.",
}


def profile_error(fields: list[str], message: str | None = None) -> PydanticCustomError:
    fields = list(dict.fromkeys(fields))
    if not message:
        hints = [
            REGISTRATION_HINTS.get(key, f"Check the {key.replace('_', ' ')}.") for key in fields
        ]
        message = " ".join(dict.fromkeys(hints))
    return PydanticCustomError(
        "profile_fields", "{message}", {"fields": fields, "message": message}
    )


class ProfileFields(RequestBody):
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
    lat: Latitude | None = None
    lng: Longitude | None = None

    @field_validator("phone", mode="before", check_fields=False)
    @classmethod
    def normalize_phone(cls, value: object) -> object:
        return re.sub(r"[\s()\-]", "", value) if isinstance(value, str) else value

    @model_validator(mode="before")
    @classmethod
    def vehicle_fields(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        values = data.copy()
        if "max_load_kg" in values:
            kg = values.pop("max_load_kg")
            if "max_load_g" in values or type(kg) not in (int, float) or not 0 < kg <= 1000:
                raise profile_error(["max_load_kg"], "Use one weight limit in grams or kilograms.")
            values["max_load_g"] = round(kg * 1000)
        if "vehicle_type" in values or "vehicle_number" in values:
            kind = values.pop("vehicle_type", None)
            number = values.pop("vehicle_number", None)
            if "vehicle" in values or not all(
                isinstance(v, str) and v.strip() for v in (kind, number)
            ):
                raise profile_error(
                    ["vehicle_type", "vehicle_number"], REGISTRATION_HINTS["vehicle"]
                )
            values["vehicle"] = f"{kind} {number}"
        return values


class ProfileUpdate(ProfileFields):
    model_config = ConfigDict(extra="forbid")
    avg_prep_minutes: int | None = Field(default=None, gt=0, le=2**31 - 1, strict=True)
    capacity: Capacity | None = None
    name: Name | None = None
    phone: str | None = Field(None, pattern=r"^\+?[0-9]{7,15}$")

    @model_validator(mode="after")
    def check_update(self) -> Self:
        if not self.model_fields_set or any(
            getattr(self, key) is None for key in self.model_fields_set
        ):
            raise ValueError("Supply fields to update")
        if (self.lat is None) != (self.lng is None):
            raise ValueError("Supply both coordinates")
        return self


class Register(ProfileFields, Login):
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
    home_lat: Latitude | None = None
    home_lng: Longitude | None = None
    avg_prep_minutes: int = Field(default=15, gt=0, le=2**31 - 1, strict=True)
    capacity: Capacity = 2

    @model_validator(mode="wrap")
    @classmethod
    def check_profile(cls, data: object, handler: ModelWrapValidatorHandler[Self]) -> Self:
        try:
            profile = handler(data)
        except ValidationError as exc:
            invalid = [
                str(e["loc"][0])
                for e in exc.errors(include_input=False, include_context=False)
                if e["loc"] and e["loc"][0] in cls.model_fields
            ]
            if not invalid:
                raise
            raise profile_error(invalid) from None
        profile.check_role_fields()
        return profile

    def check_role_fields(self) -> None:
        if not self.password.strip():
            raise profile_error(["password"])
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
        required = fields[self.role].copy()
        if self.role != Role.RIDER and not self.model_fields_set & {
            "lat",
            "lng",
            "home_lat",
            "home_lng",
        }:
            required -= {"lat", "lng", "home_lat", "home_lng"}
        if self.role != Role.RIDER:
            required.add("address")
        if self.role != Role.RESTAURANT:
            required.add("age")
        missing = sorted(key for key in required if getattr(self, key) is None)
        if missing:
            raise profile_error(missing)
        unexpected = self.model_fields_set & (set.union(*fields.values()) - fields[self.role])
        if self.role == Role.RIDER and self.address:
            unexpected.add("address")
        if self.role == Role.RESTAURANT and self.age:
            unexpected.add("age")
        if unexpected:
            names = sorted(unexpected)
            raise profile_error(names, "Remove fields for other roles (" + ", ".join(names) + ").")


class Registered(BaseModel):
    id: UUID
    role: Role


class PublicUser(Registered):
    phone: str | None = None
    age: int | None = None
    vehicle: str | None = None
    capacity: int | None = None
    owner_name: str | None = None
    description: str | None = None
    cuisine: str | None = None
    opens_at: str | None = None
    closes_at: str | None = None
    avg_prep_minutes: int | None = None
    lat: float | None = None
    lng: float | None = None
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
