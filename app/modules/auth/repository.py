# ADDED: Flush the user before inserting its role-specific profile.
from uuid import UUID

from sqlalchemy import insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.models import EVALUATION, Restaurant, Rider, Role, User
from app.modules.auth.schemas import Register


async def by_email(db: AsyncSession, email: str) -> User | None:
    return await db.scalar(select(User).where(User.email == email))


async def insert_user(db: AsyncSession, data: Register, encoded: str) -> User:
    user = User(
        email=data.email,
        name=data.name,
        role=data.role,
        password_hash=encoded,
        phone=data.phone,
        age=data.age,
        address=data.address,
        vehicle=data.vehicle,
        home_lat=data.home_lat,
        home_lng=data.home_lng,
    )
    db.add(user)
    await db.flush()
    if data.role == Role.RIDER:
        db.add(Rider(id=user.id, capacity=data.capacity, max_load_g=data.max_load_g))
    elif data.role == Role.RESTAURANT:
        db.add(
            Restaurant(
                id=user.id,
                name=data.name,
                lat=data.lat,
                lng=data.lng,
                owner_name=data.owner_name,
                description=data.description,
                cuisine=data.cuisine,
                opens_at=data.opens_at,
                closes_at=data.closes_at,
                avg_prep_minutes=data.avg_prep_minutes,
            )
        )
    return user


async def create_admin(db: AsyncSession, email: str, encoded: str) -> User:
    stmt = pg_insert(User).values(name="Admin", email=email, password_hash=encoded, role=Role.ADMIN)
    await db.execute(stmt.on_conflict_do_nothing(index_elements=[User.email]))
    user = await by_email(db, email)
    if user is None:
        raise RuntimeError("Could not seed admin")
    return user


async def get_user(db: AsyncSession, user_id: UUID, *, lock: bool = False) -> User | None:
    # FIXED: FOR NO KEY UPDATE serializes membership changes without upgrading FK locks.
    return await db.get(User, user_id, with_for_update={"key_share": True} if lock else None)


async def create_profiles(
    db: AsyncSession, role: Role, count: int, lat: float, lng: float, capacity: int
) -> list[UUID]:
    if not count:
        return []
    rows: list[dict[str, object]] = [
        dict(role=role, sandbox_id=EVALUATION, name=f"{role.value} {n + 1}") for n in range(count)
    ]
    if role == Role.CUSTOMER:
        for row in rows:
            row.update(home_lat=lat, home_lng=lng)
    ids = list(
        await db.scalars(insert(User).returning(User.id, sort_by_parameter_order=True), rows)
    )
    if role == Role.RIDER:
        await db.execute(
            insert(Rider),
            [{"id": uid, "capacity": capacity, "sandbox_id": EVALUATION} for uid in ids],
        )
    elif role == Role.RESTAURANT:
        await db.execute(
            insert(Restaurant),
            [
                {"id": uid, "name": row["name"], "lat": lat, "lng": lng}
                for uid, row in zip(ids, rows, strict=True)
            ],
        )
    return ids
