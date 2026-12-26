# ADDED: The public registration schema excludes administrators.
from fastapi import APIRouter, Request

from app.core.rate_limit import limit
from app.modules.auth import service
from app.modules.auth.deps import DB, CurrentUser
from app.modules.auth.schemas import Login, PublicUser, Register, Registered, Token

router = APIRouter(prefix="/api/auth", tags=["Authentication"])


@router.post("/register", status_code=201, summary="Register a customer, restaurant or rider")
async def register(data: Register, db: DB) -> Registered:
    """
    Public. Choose a new email and password. Customers can set both home coordinates.
    Restaurants require `lat` and `lng`. Riders can set `capacity` from 1 to 5. Admin accounts
    are seeded privately.
    """
    return await service.register(db, data)


@router.post("/login", summary="Get an access token")
async def login(request: Request, data: Login, db: DB) -> Token:
    """
    Public. Use the registered email and password. Copy `access_token` into **Authorize**.
    `expires_in` is in seconds.
    """
    ip = request.client.host if request.client else "unknown"
    await limit(request, "login", ip + ":" + data.email)
    return await service.login(db, request.app.state.settings, data)


@router.get("/me", summary="Read the signed-in profile")
async def profile(actor: CurrentUser, db: DB) -> PublicUser:
    """Any signed-in user can check the ID and role attached to the current token."""
    return await service.profile(db, actor)
