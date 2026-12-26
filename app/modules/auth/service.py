# ADDED: Commit the identity and its profile together.
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import security
from app.core.config import Settings
from app.core.db import Database
from app.core.errors import AppError
from app.modules.auth import repository
from app.modules.auth.models import Rider, Role, User
from app.modules.auth.schemas import (
    Actor,
    DeliveryAddress,
    Login,
    Point,
    PublicUser,
    Register,
    Registered,
    Token,
)


async def register(db: Database, data: Register) -> Registered:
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


async def profile(db: Database, actor: Actor) -> PublicUser:
    user = await db.transaction(lambda session: repository.get_user(session, actor.id))
    if not user or user.role != actor.role:
        raise security.unauthenticated()
    result = PublicUser(
        id=user.id, role=user.role, name=user.name, email=user.email, address=user.address
    )
    if user.home_lat is not None and user.home_lng is not None:
        result.home = Point(lat=user.home_lat, lng=user.home_lng)
    if actor.role == Role.RIDER:
        rider = await db.transaction(lambda s: s.get(Rider, actor.id))
        if rider:
            result.max_load_g, result.load_g = rider.max_load_g, rider.load_g
            result.active_orders, result.reserved_slots = rider.active_orders, rider.reserved_slots
    return result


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


# ADDED: Resolve saved coordinates only when the caller omitted the drop.
async def home(db: AsyncSession, uid: UUID) -> Point | None:
    user = await repository.get_user(db, uid)
    if user and user.home_lat is not None and user.home_lng is not None:
        return Point(lat=user.home_lat, lng=user.home_lng)
    return None
