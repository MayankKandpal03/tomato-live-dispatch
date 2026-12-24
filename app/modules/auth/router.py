# ADDED: The public registration schema excludes administrators.
from fastapi import APIRouter, Request

from app.core.rate_limit import limit
from app.modules.auth import service
from app.modules.auth.deps import DB, CurrentUser
from app.modules.auth.schemas import Login, PublicUser, Register, Registered, Token

router = APIRouter(prefix="/api/auth", tags=["Authentication"])


@router.post("/register", status_code=201)
async def register(data: Register, db: DB) -> Registered:
    return await service.register(db, data)


@router.post("/login")
async def login(request: Request, data: Login, db: DB) -> Token:
    ip = request.client.host if request.client else "unknown"
    await limit(request, "login", ip + ":" + data.email)
    return await service.login(db, request.app.state.settings, data)


@router.get("/me")
async def profile(actor: CurrentUser, db: DB) -> PublicUser:
    return await service.profile(db, actor)
