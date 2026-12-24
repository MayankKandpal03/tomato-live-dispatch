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
    order = await ready_order()
    uid = UUID(order["id"])
    owner, other = cohort["customers"]
    rider = cohort["riders"][0]
    path = f"/api/orders/{uid}/track"
    assert (await client.get(path, headers=bearer(other))).status_code == 404
    assert (await client.get(path, headers=bearer(rider))).status_code == 403
    assert (await client.get("/demo/")).status_code == 200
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
                    await ping(rider, 28.63, 77.21)
                    moved = await read("location")
                    assert moved["rider"]["lat"] == 28.63
                    assert moved["eta_seconds"] > snapshot["eta_seconds"]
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
                    assert data["rider"] is None
                    assert (await read("end"))["status"] == "DELIVERED"
        finally:
            server.should_exit = True
            await task
    assert not state.hub.watchers
    closed = await client.get(path, headers=bearer(owner))
    assert "event: end" in closed.text and '"rider": null' in closed.text
