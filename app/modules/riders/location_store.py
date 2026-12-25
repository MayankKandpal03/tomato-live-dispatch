# ADDED: A late sample renews presence without moving the rider backwards.
from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from redis.asyncio import Redis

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
redis.call('PUBLISH', 'evt:tracking', rider)
return changed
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
        )
    )


async def position(redis: Redis, uid: UUID, now: datetime, offline_seconds: int) -> Position | None:
    async with redis.pipeline() as pipe:
        pipe.hmget(f"rider:{uid}:loc", ["lat", "lng", "observed"])
        pipe.zscore(SEEN, str(uid))
        (lat, lng, observed), seen = await pipe.execute()
    if observed is None:
        return None
    return Position(
        point=Point(lat=float(lat), lng=float(lng)),
        observed_at=datetime.fromtimestamp(float(observed), UTC),
        seen_at=datetime.fromtimestamp(seen, UTC)
        if seen and seen > now.timestamp() - offline_seconds
        else None,
    )


async def nearby(
    redis: Redis, origin: Point, radius: float, limit: int, now: datetime, offline_seconds: int
) -> list[Nearby]:
    count = limit
    while True:
        rows = cast(
            list[tuple[str, float]],
            await redis.geosearch(
                GEO,
                longitude=origin.lng,
                latitude=origin.lat,
                radius=radius,
                unit="m",
                sort="ASC",
                count=count,
                withdist=True,
            ),
        )
        if not rows:
            return []
        scores = await redis.zmscore(SEEN, [row[0] for row in rows])
        hits = [
            Nearby(
                rider_id=uid,
                metres=distance,
                expires_at=datetime.fromtimestamp(seen + offline_seconds, UTC),
            )
            for (uid, distance), seen in zip(rows, scores, strict=True)
            if seen is not None and seen > now.timestamp() - offline_seconds
        ]
        if len(hits) >= limit or len(rows) < count:
            return hits[:limit]
        count *= 2


async def sweep(redis: Redis, now: datetime, offline_seconds: int) -> list[UUID]:
    rows = await redis.eval(SWEEP, 2, GEO, SEEN, now.timestamp() - offline_seconds)
    return [UUID(row.decode()) for row in rows]
