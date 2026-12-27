# ADDED: Turn an address into coordinates. Answers are cached and calls are spaced out.
import asyncio
import hashlib
import json

import httpx
from redis.asyncio import Redis
from redis.exceptions import RedisError
from starlette.datastructures import State

from app.core.config import Settings
from app.core.errors import AppError
from app.core.logging import logger
from app.modules.auth.schemas import Point

DAY = 86400


class Place(Point):
    label: str


async def fetch(settings: Settings, path: str, params: dict[str, str]) -> list[Place]:
    async with httpx.AsyncClient(timeout=6, headers={"User-Agent": "tomato-live/1.0"}) as http:
        response = await http.get(
            str(settings.geocoder_url).rstrip("/") + path, params={"format": "jsonv2", **params}
        )
    response.raise_for_status()
    data = response.json()
    rows = data if isinstance(data, list) else [data]
    return [
        Place(label=row["display_name"], lat=float(row["lat"]), lng=float(row["lon"]))
        for row in rows
        if "lat" in row
    ]


async def ask(redis: Redis, settings: Settings, path: str, params: dict[str, str]) -> list[Place]:
    if not settings.geocoder_url:
        raise AppError(
            "GEOCODER_UNAVAILABLE", 503, "Address search disabled. Place the pin instead"
        )
    raw = str(settings.geocoder_url) + path + json.dumps(params, sort_keys=True)
    key = "geocode:" + hashlib.sha256(raw.encode()).hexdigest()
    try:
        if saved := await redis.get(key):
            return [Place.model_validate(row) for row in json.loads(saved)]
        # Share the provider request budget across API replicas.
        for _ in range(20):
            if await redis.set("geocode:slot", 1, nx=True, px=1000):
                break
            await asyncio.sleep(0.25)
        else:
            raise AppError(
                "GEOCODER_UNAVAILABLE", 503, "Address search is busy. Place the pin instead"
            )
        places = await fetch(settings, path, params)
        await redis.set(key, json.dumps([p.model_dump() for p in places]), ex=DAY)
        return places
    except (RedisError, httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        logger.warning("geocoder_failed", error=type(exc).__name__)
        raise AppError(
            "GEOCODER_UNAVAILABLE", 503, "Address search is unavailable. Place the pin instead"
        ) from exc


async def search(state: State, query: str) -> list[Place]:
    # A flat or house number is often unknown to the map, so widen to the street, then the area.
    parts = [part.strip() for part in query.split(",") if part.strip()]
    for start in range(min(len(parts), 4)):
        params = {"q": ", ".join(parts[start:]), "limit": "5"}
        if state.settings.geocoder_countries:
            params["countrycodes"] = state.settings.geocoder_countries
        if places := await ask(state.redis, state.settings, "/search", params):
            return places
    return []


async def reverse(state: State, lat: float, lng: float) -> list[Place]:
    params = {"lat": f"{lat:.5f}", "lon": f"{lng:.5f}"}
    return await ask(state.redis, state.settings, "/reverse", params)


async def locate(state: State, address: str, *, home: bool = False) -> Place:
    if not state.settings.geocoder_url:
        fields = ["home_lat", "home_lng"] if home else ["lat", "lng"]
        raise AppError("VALIDATION_ERROR", 422, "Supply a confirmed map pin", {"fields": fields})
    places = await search(state, address)
    if not places:
        raise AppError(
            "ADDRESS_NOT_FOUND",
            422,
            "This address was not found. Place the pin on the map",
            {"fields": ["address"]},
        )
    return places[0]
