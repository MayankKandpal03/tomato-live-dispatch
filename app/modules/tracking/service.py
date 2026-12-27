# ADDED: Both transports use the same ownership, terminal and position rules.
import asyncio
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from functools import partial
from typing import Any
from uuid import UUID

from starlette.datastructures import State

from app.core.errors import AppError
from app.modules.auth.models import Role
from app.modules.auth.schemas import Actor
from app.modules.orders import service as orders
from app.modules.orders.models import Order, Status
from app.modules.tracking import repository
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
            view, sample, offline = await orders.current(state, order)
            current = await hub.latest(uid)
            if current is None:
                yield "error", {"code": "SERVICE_UNAVAILABLE"}
                return
            if current.version != order.version or current.rider_id != rider:
                order = current
                continue
            order = current
            terminal = order.status in TERMINAL
            data: dict[str, Any] = {
                "order_id": str(uid),
                "status": order.status,
                "batched": view.batched,
                "stops_before_you": view.stops_before_you,
                "pickups_before_you": view.pickups_before_you,
                "version": order.version,
                "pickup": view.pickup.model_dump(),
                "drop": view.drop.model_dump(),
                "rider": None,
                "stale": view.stale,
                "offline": offline,
                "remaining_m": view.remaining_m,
                "otp_ready": view.otp_ready,
                "eta_seconds": view.eta_seconds,
                "eta_at": view.eta_at.isoformat() if view.eta_at else None,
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
                if order.version > previous["version"] + 1:
                    missed = await state.db.transaction(
                        partial(
                            repository.stages,
                            uid=uid,
                            after=previous["version"],
                            before=order.version,
                        )
                    )
                    # A current position must never be attached to an earlier stage.
                    old_version = previous["version"]
                    for stage in missed:
                        if stage.type == order.status:
                            break
                        previous = {
                            **data,
                            "version": stage.data["version"],
                            "status": stage.type,
                            "rider": None,
                            "remaining_m": None,
                            "otp_ready": False,
                            "eta_seconds": None,
                            "eta_at": None,
                            "batched": False,
                            "stops_before_you": 0,
                            "pickups_before_you": 0,
                            "stale": False,
                            "offline": False,
                        }
                        yield "status", previous
                    if previous["version"] != old_version:
                        continue
                yield "status", data
            elif any(
                previous[key] != data[key]
                for key in (
                    "rider",
                    "stale",
                    "offline",
                    "eta_seconds",
                    "stops_before_you",
                    "pickups_before_you",
                    "otp_ready",
                )
            ):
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
