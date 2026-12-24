# ADDED: Both transports use the same ownership, terminal and position rules.
import asyncio
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from functools import partial
from typing import Any
from uuid import UUID

from redis.exceptions import RedisError
from starlette.datastructures import State

from app.core.errors import AppError
from app.modules.auth.models import Role
from app.modules.auth.schemas import Actor
from app.modules.dispatch.routing import drop
from app.modules.orders import repository as order_rows
from app.modules.orders import service as orders
from app.modules.orders.eta import eta
from app.modules.orders.models import Order, Status
from app.modules.riders.location_store import position
from app.modules.tracking.hub import Hub

type Frame = tuple[str, dict[str, Any]]
TERMINAL = {Status.CANCELLED, Status.DELIVERED}


async def authorize(state: State, uid: UUID, actor: Actor) -> Order:
    if actor.role not in (Role.CUSTOMER, Role.ADMIN):
        raise AppError("FORBIDDEN", 403, "Customer or admin required")
    order: Order = await state.db.transaction(lambda s: orders.find(s, uid, actor))
    return order


async def frames(state: State, order: Order, actor: Actor) -> AsyncGenerator[Frame]:
    hub: Hub = state.hub
    event = asyncio.Event()
    uid = order.id
    keys = {str(uid)}
    previous: dict[str, Any] = {}
    heartbeat = asyncio.get_running_loop().time() + 15
    try:
        while True:
            if actor.expires_at <= datetime.now(UTC):
                yield "error", {"code": "TOKEN_EXPIRED"}
                return
            event.clear()
            rider = order.rider_id
            if rider and order.status not in TERMINAL:
                keys.add(str(rider))
            for key in keys:
                hub.watchers[key].add(event)
            now = state.clock.now()
            sample = None
            if rider and order.status not in TERMINAL:
                try:
                    sample = await position(
                        state.redis, rider, now, state.settings.rider_offline_seconds
                    )
                except RedisError:
                    pass
            prior = None
            if order.batched_with and order.batch_last:
                prior = await state.db.transaction(partial(order_rows.get, uid=order.batched_with))
            current = await hub.latest(uid)
            if current is None:
                yield "error", {"code": "SERVICE_UNAVAILABLE"}
                return
            if current.rider_id != rider or current.batched_with != order.batched_with:
                order = current
                continue
            order = current
            terminal = order.status in TERMINAL
            if terminal:
                sample = None
            view = orders.view(order, now, state.settings)
            data: dict[str, Any] = {
                "order_id": str(uid),
                "status": order.status,
                "batched": view.batched,
                "stops_before_you": view.stops_before_you,
                "version": order.version,
                "pickup": view.pickup.model_dump(),
                "drop": view.drop.model_dump(),
                "rider": None,
                "stale": bool(rider and not terminal and (not sample or not sample.seen_at)),
                "eta_seconds": eta(
                    view,
                    now,
                    state.settings,
                    sample.point if sample and sample.seen_at else None,
                    drop(prior) if prior and prior.status not in TERMINAL else None,
                ),
            }
            if sample:
                data["rider"] = {
                    "id": str(rider),
                    **sample.point.model_dump(),
                    "ts": sample.observed_at.timestamp(),
                }
            if not previous:
                yield "snapshot", data
            elif previous["version"] != order.version:
                yield "status", data
            elif previous["rider"] != data["rider"] or previous["stale"] != data["stale"]:
                yield "location", data
            if terminal:
                yield "end", {"status": order.status, "order_id": str(uid)}
                return
            previous = data
            loop = asyncio.get_running_loop()
            if loop.time() >= heartbeat:
                yield "heartbeat", {}
                heartbeat = loop.time() + 15
            remaining = (actor.expires_at - datetime.now(UTC)).total_seconds()
            try:
                await asyncio.wait_for(event.wait(), min(5, remaining))
            except TimeoutError:
                continue
    finally:
        for key in keys:
            hub.watchers[key].discard(event)
            if not hub.watchers[key]:
                del hub.watchers[key]
