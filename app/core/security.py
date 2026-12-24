# ADDED: Password work runs outside the event loop and database transaction.
import asyncio
from datetime import UTC, datetime
from uuid import UUID

import jwt
from pwdlib import PasswordHash

from app.core.config import Settings
from app.core.errors import AppError
from app.modules.auth.models import Role
from app.modules.auth.schemas import Actor

passwords = PasswordHash.recommended()


async def hash_password(password: str) -> str:
    return await asyncio.to_thread(passwords.hash, password)


async def verify_password(password: str, encoded: str) -> bool:
    return await asyncio.to_thread(passwords.verify, password, encoded)


def unauthenticated() -> AppError:
    return AppError("UNAUTHENTICATED", 401, "Invalid credentials")


def issue(settings: Settings, user_id: UUID, role: Role, ttl_minutes: int) -> str:
    now = int(datetime.now(UTC).timestamp())
    claims = {"sub": str(user_id), "role": role.value, "iat": now, "exp": now + ttl_minutes * 60}
    return jwt.encode(claims, settings.jwt_secret.get_secret_value(), algorithm="HS256")


def decode(settings: Settings, token: str) -> Actor:
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret.get_secret_value(),
            algorithms=["HS256"],
            leeway=10,
            options={"require": ["sub", "role", "iat", "exp"]},
        )
        issued, expires = claims["iat"], claims["exp"]
        if type(issued) is not int or type(expires) is not int or expires <= issued:
            raise unauthenticated()
        return Actor(
            id=UUID(claims["sub"]),
            role=Role(claims["role"]),
            expires_at=datetime.fromtimestamp(expires, UTC),
        )
    except (jwt.InvalidTokenError, ValueError, TypeError, OverflowError, OSError):
        raise unauthenticated() from None
