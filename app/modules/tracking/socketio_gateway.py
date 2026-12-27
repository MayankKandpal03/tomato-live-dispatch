# ADDED: Socket.IO clients receive the same verified payloads as SSE.
import asyncio
from contextlib import aclosing
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import socketio  # type: ignore[import-untyped]
from fastapi import FastAPI
from pydantic import ValidationError

from app.core.errors import AppError
from app.core.metrics import connections
from app.core.rate_limit import take
from app.core.security import decode
from app.modules.auth.models import Role
from app.modules.auth.schemas import Actor
from app.modules.orders.models import Order
from app.modules.riders.schemas import Ping
from app.modules.riders.service import ping
from app.modules.tracking.service import authorize, frames


def install(app: FastAPI) -> None:
    state = app.state
    server = socketio.AsyncServer(
        async_mode="asgi",
        transports=["websocket"],
        cors_allowed_origins=state.settings.cors_origins or None,
    )
    app.mount("/socket.io", socketio.ASGIApp(server, socketio_path=None))
    actors: dict[str, Actor] = {}
    tasks: dict[str, dict[str, asyncio.Task[None]]] = {}

    async def expire(sid: str, actor: Actor) -> None:
        await asyncio.sleep((actor.expires_at - datetime.now(UTC)).total_seconds())
        await server.disconnect(sid)

    async def connect(sid: str, environ: dict[str, Any], auth: Any = None) -> bool:
        try:
            actor = decode(state.settings, auth["token"])
        except (AppError, KeyError, TypeError):
            return False
        if actor.expires_at <= datetime.now(UTC):
            return False
        actors[sid] = actor
        tasks[sid] = {"expiry": asyncio.create_task(expire(sid, actor))}
        if actor.role == Role.RIDER:
            await server.enter_room(sid, "rider:" + str(actor.id))
        return True

    async def disconnect(sid: str, reason: str) -> None:
        actors.pop(sid, None)
        for task in tasks.pop(sid, {}).values():
            if task != asyncio.current_task():
                task.cancel()

    async def forward(sid: str, order: Order, actor: Actor) -> None:
        with connections.labels("socketio").track_inprogress():
            async with aclosing(frames(state, order, actor)) as events:
                async for name, data in events:
                    if name != "heartbeat":
                        await server.emit("order:" + name, data, to=sid)

    async def subscribe(sid: str, data: Any) -> dict[str, bool]:
        try:
            uid = UUID(str(data["order_id"]))
            actor = actors[sid]
            order = await authorize(state, uid, actor)
            active = tasks[sid]
        except (AppError, KeyError, TypeError, ValueError):
            return {"ok": False}
        task = active.get("order:" + str(uid))
        if not task or task.done():
            active["order:" + str(uid)] = asyncio.create_task(forward(sid, order, actor))
        return {"ok": True}

    async def unsubscribe(sid: str, data: Any) -> None:
        if isinstance(data, dict) and (
            task := tasks.get(sid, {}).pop("order:" + str(data.get("order_id")), None)
        ):
            task.cancel()

    async def location(sid: str, data: Any) -> dict[str, bool]:
        actor = actors[sid]
        if actor.role != Role.RIDER:
            return {"ok": False}
        try:
            await take(state, "location", actor.id)
            await ping(
                state.redis,
                actor,
                Ping.model_validate(data),
                state.clock.now(),
                state.settings.rider_offline_seconds,
            )
        except (AppError, ValidationError):
            return {"ok": False}
        return {"ok": True}

    async def notify(data: dict[str, str]) -> None:
        name = "offer:new" if data["type"] == "OFFER_CREATED" else "offer:expired"
        await server.emit(
            name,
            {"order_id": data["order_id"], "offer_id": data["offer_id"]},
            room="rider:" + data["rider_id"],
        )

    state.notify = notify
    server.on("connect", connect)
    server.on("disconnect", disconnect)
    server.on("order:subscribe", subscribe)
    server.on("order:unsubscribe", unsubscribe)
    server.on("rider:location", location)
