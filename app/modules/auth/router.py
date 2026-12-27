# ADDED: The public registration schema excludes administrators.
from typing import Annotated

from fastapi import APIRouter, Query, Request

from app.core import geocode
from app.core.errors import AppError
from app.core.rate_limit import limit
from app.modules.auth import service
from app.modules.auth.deps import DB, CurrentUser, Customer
from app.modules.auth.schemas import (
    DeliveryAddress,
    Login,
    ProfileUpdate,
    PublicUser,
    Register,
    Registered,
    Token,
)

router = APIRouter(prefix="/api/auth", tags=["Authentication"])


@router.post("/register", status_code=201, summary="Register a customer, restaurant or rider")
async def register(data: Register, request: Request) -> Registered:
    """
    Public. Choose a new email and password. All roles need a phone.
    Customers supply age, address and both home coordinates. With a configured address
    provider, customers and restaurants may omit both coordinates to look up their address.
    Restaurants require an address, lat/lng, owner_name, description, cuisine and hours.
    Provide opens_at and closes_at in HH:MM format.
    Riders supply age, vehicle, max_load_g and up to two slots. Admin accounts
    are seeded privately.
    """
    await limit(request, "register", request.client.host if request.client else "unknown")
    return await service.register(request.app.state, data)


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


@router.patch("/me", summary="Edit your profile")
async def update(request: Request, data: ProfileUpdate, actor: CurrentUser) -> PublicUser:
    """Update only your own role's fields. Use lat and lng together to confirm an address.
    Rider slot and weight limits must cover all pending and accepted deliveries.
    """
    return await service.update_profile(request.app.state, actor, data)


@router.post("/address", summary="Change the delivery address for future orders")
async def address(data: DeliveryAddress, db: DB, actor: Customer) -> DeliveryAddress:
    """Save a complete address and confirmed pin. Existing orders keep their destination."""
    return await service.change_address(db, actor, data)


@router.get("/geocode", summary="Find coordinates for an address")
async def find_address(
    request: Request,
    q: Annotated[str | None, Query(min_length=3, max_length=500)] = None,
    lat: Annotated[float | None, Query(ge=-85.05, le=85.05)] = None,
    lng: Annotated[float | None, Query(ge=-180, le=180)] = None,
) -> list[geocode.Place]:
    """
    Public, for the sign-up form. Send `q` to search for an address, or `lat` and `lng` to name
    a point. An optional Nominatim-compatible service supplies matches. No match returns [].
    """
    await limit(request, "geocode", request.client.host if request.client else "unknown")
    state = request.app.state
    if q and q.strip() and lat is None and lng is None:
        return await geocode.search(state, q)
    if q is not None or lat is None or lng is None:
        raise AppError("VALIDATION_ERROR", 422, "Send an address or both coordinates")
    return await geocode.reverse(state, lat, lng)
