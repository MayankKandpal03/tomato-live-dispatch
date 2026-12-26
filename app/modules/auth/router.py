# ADDED: The public registration schema excludes administrators.
from fastapi import APIRouter, Request

from app.core.rate_limit import limit
from app.modules.auth import service
from app.modules.auth.deps import DB, CurrentUser, Customer
from app.modules.auth.schemas import DeliveryAddress, Login, PublicUser, Register, Registered, Token

router = APIRouter(prefix="/api/auth", tags=["Authentication"])


@router.post("/register", status_code=201, summary="Register a customer, restaurant or rider")
async def register(data: Register, db: DB) -> Registered:
    """
    Public. Choose a new email and password. All roles need a phone.
    Customers supply age, address and both home coordinates.
    Restaurants require an address, lat/lng, owner_name, description, cuisine and hours.
    Provide opens_at and closes_at in HH:MM format.
    Riders supply age, vehicle, max_load_g and up to two slots. Admin accounts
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


@router.post("/address", summary="Change the delivery address for future orders")
async def address(data: DeliveryAddress, db: DB, actor: Customer) -> DeliveryAddress:
    """Save a complete address and confirmed pin. Existing orders keep their destination."""
    return await service.change_address(db, actor, data)
