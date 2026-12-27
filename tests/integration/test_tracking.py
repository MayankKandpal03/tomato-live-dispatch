# ADDED: Run over loopback so an HTTP test transport cannot buffer the stream.
import asyncio
import json
import socket
from uuid import UUID

import httpx
import uvicorn
from conftest import bearer
from websockets.asyncio.client import connect

from app.modules.dispatch.matcher import dispatch
from app.modules.tracking.hub import relay


async def test_live_order_and_privacy(client, state, cohort, ready_order, ping):
    # FIXED: Earlier test cohorts can leave more than one outbox page.
    from app.modules.tracking.repository import unpublished

    while await state.db.transaction(unpublished):
        await relay(state.db, state.redis, state.clock)
    order = await ready_order()
    uid = UUID(order["id"])
    owner, other = cohort["customers"]
    rider = cohort["riders"][0]
    path = f"/api/orders/{uid}/track"
    assert (await client.get(path, headers=bearer(other))).status_code == 404
    assert (await client.get(path, headers=bearer(rider))).status_code == 403
    assert (await client.get(path, params={"token": owner["token"]})).status_code == 401
    await ping(rider)
    await dispatch(state.db, state.redis, state.clock, state.settings, uid, 0)
    url = f"/api/riders/{rider['id']}/offers"
    item = (await client.get(url, headers=bearer(rider))).json()["offers"][0]
    result = await client.post(f"{url}/{item['offer_id']}/accept", headers=bearer(rider))
    assert result.status_code == 200
    server = uvicorn.Server(uvicorn.Config(client._transport.app, lifespan="off", log_config=None))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        addr = "127.0.0.1:" + str(sock.getsockname()[1])
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(10):
                while not server.started:  # noqa: ASYNC110 - uvicorn exposes a flag
                    await asyncio.sleep(0.01)
                async with connect("ws://" + addr + "/socket.io/?EIO=4&transport=websocket") as ws:
                    assert (await ws.recv()).startswith("0")
                    await ws.send("40" + json.dumps({"token": owner["token"]}))
                    assert (await ws.recv()).startswith("40")
                    await ws.send("421" + json.dumps(["order:subscribe", {"order_id": str(uid)}]))
                    assert (await ws.recv()).startswith("431")
                    assert "order:snapshot" in await ws.recv()
                async with (
                    httpx.AsyncClient(base_url="http://" + addr) as live,
                    live.stream("GET", path, headers=bearer(owner)) as response,
                ):
                    assert response.status_code == 200
                    lines = response.aiter_lines()

                    async def read(kind):
                        assert await anext(lines) == "event: " + kind
                        assert (await anext(lines)).startswith("id:")
                        data = json.loads((await anext(lines))[6:])
                        assert await anext(lines) == ""
                        return data

                    snapshot = await read("snapshot")
                    assert snapshot["rider"]["id"] == rider["id"]
                    assert snapshot["pickups_before_you"] == 1
                    await ping(rider, 28.63, 77.21)
                    moved = await read("location")
                    assert moved["rider"]["lat"] == 28.63
                    assert moved["eta_seconds"] > snapshot["eta_seconds"]
                    await ping(rider)
                    await read("location")
                    for status in ("PICKED_UP", "DELIVERED"):
                        result = await client.post(
                            f"/api/orders/{uid}/status",
                            headers=bearer(rider),
                            json={"status": status},
                        )
                        assert result.status_code == 200
                        await relay(state.db, state.redis, state.clock)
                        data = await read("status")
                        assert data["status"] == status
                        assert data["pickups_before_you"] == 0
                    assert data["rider"] is None
                    assert (await read("end"))["status"] == "DELIVERED"
        finally:
            server.should_exit = True
            await task
    assert not state.hub.watchers
    closed = await client.get(path, headers=bearer(owner))
    assert "event: end" in closed.text and '"rider": null' in closed.text


async def stream_for(state, cohort, order):
    from app.core.security import decode
    from app.modules.tracking.service import authorize, frames

    actor = decode(state.settings, cohort["customers"][0]["token"])
    current = await authorize(state, UUID(order["id"]), actor)
    return frames(state, current, actor)


async def test_current_eta(client, state, cohort, ready_order, assign, ping):
    from datetime import datetime

    rider = cohort["riders"][0]
    customer = bearer(cohort["customers"][0])
    order = await ready_order(drop={"lat": 28.61, "lng": 77.22})
    await ping(rider)
    await assign(order, rider)
    path = "/api/orders/" + order["id"]
    await client.post(path + "/status", headers=bearer(rider), json={"status": "PICKED_UP"})
    await ping(rider, 28.61, 77.22)
    stream = await stream_for(state, cohort, order)
    _, frame = await anext(stream)
    await stream.aclose()
    detail = (await client.get(path, headers=customer)).json()
    page = (await client.get("/api/orders", headers=customer)).json()["items"][0]
    support = (
        await client.post(
            "/api/support/ask",
            headers=customer,
            json={"question": "where is my order?", "order_id": order["id"]},
        )
    ).json()
    assert [x["eta_seconds"] for x in (detail, page, frame, support)] == [30] * 4
    assert (datetime.fromisoformat(frame["eta_at"]) - state.clock.now()).total_seconds() == 30


async def test_old_position_before_offline(state, clock, cohort, ready_order, assign, ping):
    rider = cohort["riders"][0]
    order = await ready_order()
    await ping(rider, ts=100)
    await assign(order, rider)
    for seconds, stale, offline in ((30, False, False), (1, True, False), (29, True, True)):
        clock.advance(seconds)
        stream = await stream_for(state, cohort, order)
        _, frame = await anext(stream)
        await stream.aclose()
        assert frame["stale"] is stale
        assert frame["offline"] is offline
    await ping(rider, ts=99)
    stream = await stream_for(state, cohort, order)
    _, frame = await anext(stream)
    await stream.aclose()
    assert frame["stale"] and not frame["offline"]


async def test_status_burst(client, state, cohort, place, pay):
    order = await place()
    await pay(order)
    stream = await stream_for(state, cohort, order)
    assert (await anext(stream))[1]["status"] == "PLACED"
    for status in ("ACCEPTED", "READY"):
        res = await client.post(
            "/api/orders/" + order["id"] + "/status",
            headers=bearer(cohort["restaurants"][0]),
            json={"status": status},
        )
        assert res.status_code == 200
    await relay(state.db, state.redis, state.clock)
    for status in ("ACCEPTED", "READY"):
        name, frame = await asyncio.wait_for(anext(stream), 6)
        assert (name, frame["status"]) == ("status", status)
    await stream.aclose()


async def test_store_failure_is_not_rider_silence(
    state, client, clock, cohort, ready_order, assign, ping, monkeypatch
):
    from redis.exceptions import RedisError

    rider = cohort["riders"][0]
    order = await ready_order()
    clock.advance(1800)
    await ping(rider)
    await assign(order, rider)

    def unavailable():
        raise RedisError("location read failed")

    monkeypatch.setattr(state.redis, "pipeline", unavailable)
    stream = await stream_for(state, cohort, order)
    _, snapshot = await anext(stream)
    await stream.aclose()
    assert snapshot["offline"] is None and snapshot["stale"] and snapshot["rider"] is None
    reply = await client.post(
        "/api/support/ask",
        headers=bearer(cohort["customers"][0]),
        json={"order_id": order["id"], "question": "Why is it late?"},
    )
    assert reply.json()["delay_reason"] == "UNKNOWN"


async def test_eta_refresh_without_ping(state, clock, cohort, client, place, pay):
    from contextlib import aclosing

    from app.core.security import decode
    from app.modules.tracking.service import authorize, frames

    order = await place()
    await pay(order)
    response = await client.post(
        f"/api/orders/{order['id']}/status",
        headers=bearer(cohort["restaurants"][0]),
        json={"status": "ACCEPTED"},
    )
    assert response.status_code == 200
    owner = decode(state.settings, cohort["customers"][0]["token"])
    current = await authorize(state, UUID(order["id"]), owner)
    async with aclosing(frames(state, current, owner)) as events:
        _, before = await anext(events)
        clock.advance(300)
        kind, after = await asyncio.wait_for(anext(events), 7)
        assert kind == "location"
        assert after["eta_seconds"] == before["eta_seconds"] - 300
