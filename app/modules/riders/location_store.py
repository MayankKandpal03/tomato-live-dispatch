# ADDED: A late sample renews presence without moving the rider backwards.
from datetime import UTC, datetime
from uuid import UUID

from redis.asyncio import Redis

from app.core.redis import tracking_channel
from app.modules.auth.schemas import Point
from app.modules.riders.schemas import Nearby, Ping, Position

GEO = "riders:geo"
SEEN = "riders:last_seen"
STORE = """
local rider, lat, lng, ts, now = unpack(ARGV)
local old = redis.call('HMGET', KEYS[3], 'lat', 'lng', 'ts')
local changed = 0
if ts == '' or not old[3] or tonumber(ts) > tonumber(old[3]) then
    redis.call('HSET', KEYS[3], 'lat', lat, 'lng', lng, 'ts', ts ~= '' and ts or now,
              'observed', now)
    changed = 1
else
    lat, lng = old[1], old[2]
end
redis.call('EXPIRE', KEYS[3], 86400)
redis.call('GEOADD', KEYS[1], lng, lat, rider)
redis.call('ZADD', KEYS[2], 'GT', now, rider)
redis.call('PUBLISH', ARGV[6], rider)
return changed
"""
# Read coordinates and presence together so a new ping cannot revive old coordinates.
NEARBY = """
local rows = redis.call('GEOSEARCH', KEYS[1], 'FROMLONLAT', ARGV[1], ARGV[2],
    'BYRADIUS', ARGV[3], 'm', 'ASC', 'COUNT', ARGV[4], 'WITHDIST')
for _, row in ipairs(rows) do
    row[3] = redis.call('ZSCORE', KEYS[2], row[1])
end
return rows
"""
SWEEP = """
local ids = redis.call('ZRANGEBYSCORE', KEYS[2], '-inf', ARGV[1], 'LIMIT', 0, 200)
if #ids > 0 then
    redis.call('ZREM', KEYS[1], unpack(ids))
    redis.call('ZREM', KEYS[2], unpack(ids))
end
return ids
"""


async def store(redis: Redis, uid: UUID, data: Ping, now: datetime) -> bool:
    return bool(
        await redis.eval(
            STORE,
            3,
            GEO,
            SEEN,
            f"rider:{uid}:loc",
            str(uid),
            data.lat,
            data.lng,
            data.ts if data.ts is not None else "",
            now.timestamp(),
            tracking_channel(redis),
        )
    )


async def position(redis: Redis, uid: UUID, now: datetime, offline_seconds: int) -> Position | None:
    return (await positions(redis, {uid}, now, offline_seconds)).get(uid)


async def positions(
    redis: Redis, ids: set[UUID], now: datetime, offline_seconds: int
) -> dict[UUID, Position]:
    if not ids:
        return {}
    riders = list(ids)
    async with redis.pipeline() as pipe:
        for uid in riders:
            pipe.hmget(f"rider:{uid}:loc", ["lat", "lng", "observed"])
        pipe.zmscore(SEEN, [str(uid) for uid in riders])
        rows = await pipe.execute()
    scores = rows.pop()
    return {
        uid: Position(
            point=Point(lat=float(lat), lng=float(lng)),
            observed_at=datetime.fromtimestamp(float(observed), UTC),
            seen_at=datetime.fromtimestamp(seen, UTC)
            if seen is not None and seen > now.timestamp() - offline_seconds
            else None,
        )
        for uid, (lat, lng, observed), seen in zip(riders, rows, scores, strict=True)
        if observed is not None
    }


async def nearby(
    redis: Redis, origin: Point, radius: float, limit: int, now: datetime, offline_seconds: int
) -> list[Nearby]:
    count = limit
    while True:
        rows = await redis.eval(NEARBY, 2, GEO, SEEN, origin.lng, origin.lat, radius, count)
        hits = [
            Nearby(
                rider_id=UUID(uid.decode()),
                metres=float(distance),
                expires_at=datetime.fromtimestamp(float(seen) + offline_seconds, UTC),
            )
            for uid, distance, seen in rows
            if seen is not None and float(seen) > now.timestamp() - offline_seconds
        ]
        if len(hits) >= limit or len(rows) < count:
            return hits[:limit]
        count *= 2


async def sweep(redis: Redis, now: datetime, offline_seconds: int) -> list[UUID]:
    rows = await redis.eval(SWEEP, 2, GEO, SEEN, now.timestamp() - offline_seconds)
    return [UUID(row.decode()) for row in rows]
