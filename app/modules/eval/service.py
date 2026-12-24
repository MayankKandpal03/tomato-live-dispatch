# ADDED: Every evaluation call creates a fresh cohort without usable passwords.
from uuid import UUID

from app.core.config import Settings
from app.core.db import Database
from app.core.security import issue
from app.modules.auth.models import Role
from app.modules.auth.service import create_eval_profiles
from app.modules.eval.schemas import ActorBatch, ActorRequest, Identity, RiderIdentity


async def seed(db: Database, settings: Settings, data: ActorRequest) -> ActorBatch:
    counts = (data.riders, data.restaurants, data.customers)
    near = (data.near.lat, data.near.lng)
    profiles = await db.transaction(
        lambda session: create_eval_profiles(session, counts, near, data.rider_capacity)
    )

    def token(uid: UUID, role: Role) -> str:
        return issue(settings, uid, role, 1440)

    return ActorBatch(
        riders=[
            RiderIdentity(id=uid, token=token(uid, Role.RIDER), capacity=data.rider_capacity)
            for uid in profiles[Role.RIDER]
        ],
        restaurants=[
            Identity(id=uid, token=token(uid, Role.RESTAURANT)) for uid in profiles[Role.RESTAURANT]
        ],
        customers=[
            Identity(id=uid, token=token(uid, Role.CUSTOMER)) for uid in profiles[Role.CUSTOMER]
        ],
    )
