# ADDED: Commit the identity and its profile together.
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import State

from app.core import geocode, security
from app.core.config import Settings
from app.core.db import Database
from app.core.errors import AppError
from app.modules.auth import repository
from app.modules.auth.models import Restaurant, Rider, Role, User
from app.modules.auth.schemas import (
    Actor,
    DeliveryAddress,
    Login,
    Point,
    ProfileUpdate,
    PublicUser,
    Register,
    Registered,
    Token,
)


async def register(state: State, data: Register) -> Registered:
    db: Database = state.db
    # ADDED: Finish optional external lookup before holding any database locks.
    if data.address and data.lat is None and data.home_lat is None:
        place = await geocode.locate(state, data.address, home=data.role == Role.CUSTOMER)
        if data.role == Role.CUSTOMER:
            data.home_lat, data.home_lng = place.lat, place.lng
        else:
            data.lat, data.lng = place.lat, place.lng
    encoded = await security.hash_password(data.password)
    user = await db.transaction(lambda session: repository.insert_user(session, data, encoded))
    return Registered(id=user.id, role=user.role)


async def seed_admin(db: Database, settings: Settings) -> UUID:
    if not settings.admin_email or not settings.admin_password:
        raise ValueError("Set ADMIN_EMAIL and ADMIN_PASSWORD")
    password = settings.admin_password.get_secret_value()
    if len(password) < 8:
        raise ValueError("Use at least eight characters for the admin password")
    email = settings.admin_email.lower()
    encoded = await security.hash_password(password)
    user = await db.transaction(lambda session: repository.create_admin(session, email, encoded))
    if user.role != Role.ADMIN:
        raise AppError("CONFLICT", 409, "Email belongs to another role")
    return user.id


async def login(db: Database, settings: Settings, data: Login) -> Token:
    user = await db.transaction(lambda session: repository.by_email(session, data.email))
    if (
        not user
        or not user.password_hash
        or not await security.verify_password(data.password, user.password_hash)
    ):
        raise security.unauthenticated()
    ttl = settings.jwt_ttl_minutes
    return Token(
        access_token=security.issue(settings, user.id, user.role, ttl), expires_in=ttl * 60
    )


async def profile(db: Database, actor: Actor, data: ProfileUpdate | None = None) -> PublicUser:
    changes = data.model_dump(exclude_unset=True) if data else {}

    async def work(session: AsyncSession) -> PublicUser:
        user = await repository.get_user(session, actor.id, lock=bool(data))
        if not user or user.role != actor.role:
            raise security.unauthenticated()
        row: Rider | Restaurant | None = None
        if actor.role == Role.RIDER:
            row = await session.get_one(Rider, actor.id, with_for_update=bool(data))
            if (
                changes.get("capacity", row.capacity) < row.active_orders + row.reserved_slots
                or changes.get("max_load_g", row.max_load_g) < row.load_g
            ):
                raise AppError("CAPACITY_EXCEEDED", 409, "Finish or release deliveries first")
        elif actor.role == Role.RESTAURANT:
            row = await session.get_one(Restaurant, actor.id, with_for_update=bool(data))
        for field, value in changes.items():
            if field in ("lat", "lng") and actor.role == Role.CUSTOMER:
                setattr(user, "home_" + field, value)
            elif field in ("name", "phone", "address", "age", "vehicle"):
                setattr(user, field, value)
                if field == "name" and isinstance(row, Restaurant):
                    row.name = value
            elif row is not None:
                setattr(row, field, value)
        if data:
            await session.flush()
        result = PublicUser.model_validate({**vars(row or user), **vars(user)})
        if user.home_lat is not None and user.home_lng is not None:
            result.home = Point(lat=user.home_lat, lng=user.home_lng)
            result.lat, result.lng = user.home_lat, user.home_lng
        return result

    return await db.transaction(work)


async def update_profile(state: State, actor: Actor, data: ProfileUpdate) -> PublicUser:
    allowed = {
        Role.CUSTOMER: {"age", "address", "lat", "lng"},
        Role.RESTAURANT: {
            "address",
            "lat",
            "lng",
            "owner_name",
            "description",
            "cuisine",
            "opens_at",
            "closes_at",
            "avg_prep_minutes",
        },
        Role.RIDER: {"age", "vehicle", "max_load_g", "capacity"},
    }
    if data.model_fields_set - {"name", "phone"} - allowed.get(actor.role, set()):
        raise AppError("VALIDATION_ERROR", 422, "Field unavailable for this role")
    if data.address and data.lat is None:
        place = await geocode.locate(state, data.address)
        data.lat, data.lng = place.lat, place.lng
    return await profile(state.db, actor, data)


async def lock_customer(db: AsyncSession, user_id: UUID) -> User:
    user = await repository.get_user(db, user_id, lock=True)
    if not user or user.role != Role.CUSTOMER:
        raise AppError("FORBIDDEN", 403, "Customer required")
    return user


async def change_address(db: Database, actor: Actor, data: DeliveryAddress) -> DeliveryAddress:
    async def work(session: AsyncSession) -> None:
        # Share the checkout lock. Existing orders retain their original address and pin.
        customer = await lock_customer(session, actor.id)
        customer.address = data.address
        customer.home_lat, customer.home_lng = data.lat, data.lng

    await db.transaction(work)
    return data


async def create_eval_profiles(
    db: AsyncSession, counts: tuple[int, int, int], near: tuple[float, float], capacity: int
) -> dict[Role, list[UUID]]:
    roles = (Role.RIDER, Role.RESTAURANT, Role.CUSTOMER)
    return {
        role: await repository.create_profiles(db, role, count, *near, capacity)
        for role, count in zip(roles, counts, strict=True)
    }
