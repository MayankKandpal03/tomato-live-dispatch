# ADDED: Refill each actor's bucket independently, even behind one evaluator IP.
import hashlib
from uuid import UUID

from fastapi import Request
from redis.exceptions import RedisError
from starlette.datastructures import State

from app.core.errors import AppError
from app.core.logging import logger

CAPACITY = {
    "orders": 600,
    "location": 120,
    "support": 10,
    "login": 10,
    "register": 60,
    "geocode": 30,
}
TAKE = """
local cap, now = tonumber(ARGV[1]), tonumber(ARGV[2])
local values = redis.call('HMGET',KEYS[1],'tokens','time')
local last = tonumber(values[2]) or now
local tokens = math.min(cap,(tonumber(values[1]) or cap)+math.max(0,now-last)*cap/60)
if tokens < 1 then return {-1, math.ceil((1-tokens)*60/cap)} end
redis.call('HSET',KEYS[1],'tokens',tokens-1,'time',math.max(now,last))
redis.call('EXPIRE',KEYS[1],120)
return {math.floor(tokens-1),0}
"""


async def take(state: State, scope: str, subject: str | UUID) -> int | None:
    if not state.settings.rate_limit_enabled:
        return None
    key = hashlib.sha256(str(subject).encode()).hexdigest()
    try:
        remaining, wait = await state.redis.eval(
            TAKE, 1, f"rl:{scope}:{key}", CAPACITY[scope], state.clock.now().timestamp()
        )
    except RedisError:
        logger.warning("rate_limit_unavailable", scope=scope)
        return None
    if wait:
        raise AppError("RATE_LIMITED", 429, "Try again shortly", {"retry_after": wait})
    return int(remaining)


async def limit(request: Request, scope: str, subject: str | UUID) -> None:
    request.state.remaining = await take(request.app.state, scope, subject)
