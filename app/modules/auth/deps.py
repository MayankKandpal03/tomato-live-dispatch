# ADDED: Signed identity is sufficient for the rider ping path.
from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.db import Database
from app.core.errors import AppError
from app.core.security import decode, unauthenticated
from app.modules.auth.models import Role
from app.modules.auth.schemas import Actor


async def database(request: Request) -> Database:
    db: Database = request.app.state.db
    return db


async def current_actor(
    request: Request,
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))
    ],
) -> Actor:
    if credentials is None:
        raise unauthenticated()
    return decode(request.app.state.settings, credentials.credentials)


DB = Annotated[Database, Depends(database)]
CurrentUser = Annotated[Actor, Depends(current_actor)]


def require_role(*roles: Role) -> Callable[[Actor], Awaitable[Actor]]:
    async def allowed(actor: CurrentUser) -> Actor:
        if actor.role not in roles:
            raise AppError("FORBIDDEN", 403, "Access denied")
        return actor

    return allowed


Customer = Annotated[Actor, Depends(require_role(Role.CUSTOMER))]
RiderUser = Annotated[Actor, Depends(require_role(Role.RIDER))]
Admin = Annotated[Actor, Depends(require_role(Role.ADMIN))]
