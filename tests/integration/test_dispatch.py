# ADDED: Use independent PostgreSQL transactions and a test-specific queue.
import asyncio
from uuid import UUID, uuid4

import pytest
from conftest import bearer
from sqlalchemy import func, update

from app.modules.admin.repository import invariants
from app.modules.dispatch import queue
from app.modules.dispatch.matcher import dispatch
from app.modules.dispatch.models import Offer


def path(rider):
    return f"/api/riders/{rider['id']}/offers"


async def offers(client, rider):
    response = await client.get(path(rider), headers=bearer(rider))
    assert response.status_code == 200
    return response.json()["offers"]


async def test_dispatch_failure_and_idle_retry_do_not_renew_readiness(state, monkeypatch):
    monkeypatch.setattr(queue, "STREAM", "test:" + str(uuid4()))
    await state.redis.xgroup_create(queue.STREAM, queue.GROUP, id="0", mkstream=True)

    async def fail(*args):
        raise RuntimeError("dispatch unavailable")

    monkeypatch.setattr(queue, "dispatch", fail)
    args = state.db, state.redis, state.clock, state.settings
    await queue.enqueue(state.redis, uuid4(), 0)
    assert await queue.consume(*args) is False
    assert await queue.consume(*args) is False
    pending = await state.redis.xpending_range(queue.STREAM, queue.GROUP, "-", "+", 1)
    await state.redis.xack(queue.STREAM, queue.GROUP, pending[0]["message_id"])
    assert await queue.consume(*args) is True
    await state.redis.delete(queue.STREAM)


@pytest.mark.race
async def test_capacity_and_accept_replays(client, cohort, state, ping, ready_order):
    rider, other, _ = cohort["riders"]
    await ping(rider)
    orders = await asyncio.gather(*(ready_order() for _ in range(5)))
    await asyncio.gather(
        *(
            dispatch(state.db, state.redis, state.clock, state.settings, UUID(o["id"]), 0)
            for o in orders
            for _ in range(8)
        )
    )
    pending = await offers(client, rider)
    assert len(pending) == len({row["order_id"] for row in pending}) == 2
    assert set(pending[0]) == {"order_id", "offer_id"}
    target = "/" + pending[0]["offer_id"] + "/accept"
    assert (await client.post(path(other) + target, headers=bearer(other))).status_code == 404
    assert (await client.post(path(rider) + target, headers=bearer(other))).status_code == 403

    async def accept():
        return await client.post(path(rider) + target, headers=bearer(rider))

    results = await asyncio.gather(*(accept() for _ in range(50)))
    assert {r.status_code for r in results} == {200}
    assert len(await offers(client, rider)) == 1
    assert (await state.db.transaction(invariants))["violations"] == 0
    for item, status, actor in (
        (pending[0], "PICKED_UP", rider),
        (pending[0], "DELIVERED", rider),
        (pending[1], "CANCELLED", cohort["restaurants"][0]),
    ):
        result = await client.post(
            f"/api/orders/{item['order_id']}/status",
            json={"status": status},
            headers=bearer(actor),
        )
        assert result.status_code == 200, result.text
    assert (await accept()).status_code == 200
    assert (await offers(client, rider)) == []
    assert (await state.db.transaction(invariants))["violations"] == 0
    assert (await client.get("/api/admin/invariants", headers=bearer(rider))).status_code == 403


async def test_queue_timeout_and_next_rider(client, cohort, state, ping, ready_order, monkeypatch):
    monkeypatch.setattr(queue, "STREAM", "test:" + str(uuid4()))
    near, far, _ = cohort["riders"]
    await ping(near)
    await ping(far, 28.62, 77.2)
    order = await ready_order()
    uid = UUID(order["id"])
    assert await offers(client, near) == []
    for _ in range(2):
        await queue.consume(state.db, state.redis, state.clock, state.settings)
    pending = await offers(client, near)
    assert len(pending) == 1 and pending[0]["order_id"] == str(uid)
    oid = UUID(pending[0]["offer_id"])
    async with state.db.sessions.begin() as session:
        await session.execute(update(Offer).where(Offer.id == oid).values(expires_at=func.now()))
    assert await offers(client, near) == []
    late, *_ = await asyncio.gather(
        client.post(f"{path(near)}/{oid}/accept", headers=bearer(near)),
        *(queue.expire(state.db, state.redis) for _ in range(3)),
    )
    assert late.status_code == 409 and late.json()["error"]["code"] == "OFFER_EXPIRED"
    await dispatch(state.db, state.redis, state.clock, state.settings, uid, 1)
    next_offer = (await offers(client, far))[0]
    assert next_offer["order_id"] == str(uid)
    response = await client.post(
        f"{path(far)}/{next_offer['offer_id']}/decline", headers=bearer(far)
    )
    assert response.status_code == 200
    await dispatch(state.db, state.redis, state.clock, state.settings, uid, 2)
    assert await offers(client, near) == await offers(client, far) == []
    assert (await state.db.transaction(invariants))["violations"] == 0
    await state.redis.delete(queue.STREAM)


# FIXED: Time spent waiting for the order lock counts against the last ping.
@pytest.mark.parametrize("moved", [False, True])
async def test_offline_while_waiting(
    moved, client, state, clock, cohort, ready_order, ping, monkeypatch
):
    from app.modules.dispatch import repository
    from app.modules.orders.models import Order
    from app.modules.riders.location_store import sweep

    rider, other, _ = cohort["riders"]
    order = UUID((await ready_order())["id"])
    await ping(rider)
    clock.advance(59)
    await ping(other, 28.62)
    selected = asyncio.Event()
    eligible = repository.eligible

    async def signal(*args, **kwargs):
        found = await eligible(*args, **kwargs)
        selected.set()
        return found

    monkeypatch.setattr(repository, "eligible", signal)
    async with state.db.sessions.begin() as session:
        await session.get(Order, order, with_for_update=True)
        task = asyncio.create_task(dispatch(state.db, state.redis, clock, state.settings, order, 0))
        await asyncio.wait_for(selected.wait(), 2)
        clock.advance(2)
        if moved:
            await ping(rider, 28.72)
        else:
            assert UUID(rider["id"]) in await sweep(state.redis, clock.now(), 60)
    await task
    assert not await offers(client, rider)
    assert (await offers(client, other))[0]["order_id"] == str(order)
    assert (await state.db.transaction(invariants))["violations"] == 0


async def test_no_rider_incident_resets_after_offer(
    state, clock, ready_order, cohort, ping, client
):
    from app.modules.support.repository import timeline

    uid = UUID((await ready_order())["id"])

    async def attempt(n):
        await dispatch(state.db, state.redis, clock, state.settings, uid, n)
        clock.advance(16)

    for n in range(5):
        await attempt(n)
    assert (await state.db.transaction(lambda s: timeline(s, uid))).count("NO_RIDER_AVAILABLE") == 1
    rider = cohort["riders"][0]
    await ping(rider)
    await attempt(5)
    item = (await offers(client, rider))[0]
    response = await client.post(
        path(rider) + "/" + item["offer_id"] + "/decline", headers=bearer(rider)
    )
    assert response.status_code == 200
    await attempt(6)
    await attempt(7)
    assert (await state.db.transaction(lambda s: timeline(s, uid))).count("NO_RIDER_AVAILABLE") == 2


@pytest.mark.parametrize("reason", ["signoff", "silence", "accept"])
async def test_reoffer_before_timeout(
    reason, state, client, clock, cohort, ping, ready_order, assign
):
    from app.modules.riders.jobs import reoffer_offline

    first, second, _ = cohort["riders"]
    await ping(first)
    clock.advance(50)
    await ping(second, 28.62)
    order = await ready_order()
    accept = await assign(order, first, accept=False)
    if reason == "signoff":
        url = f"/api/riders/{first['id']}/offline"
        assert (await client.post(url, headers=bearer(second))).status_code == 403
        assert (await client.post(url, headers=bearer(first))).json() == {"online": False}
    else:
        clock.advance(10)
        if reason == "silence":
            await asyncio.gather(
                *(reoffer_offline(state.db, state.redis, clock, state.settings) for _ in range(2))
            )
    assert (await client.post(accept, headers=bearer(first))).status_code == 409
    assert not await offers(client, first)
    await dispatch(state.db, state.redis, clock, state.settings, UUID(order["id"]), 1)
    assert (await offers(client, second))[0]["order_id"] == order["id"]
    assert (await state.db.transaction(invariants))["violations"] == 0


async def test_batch_never_bypasses_closer_rider(state, client, cohort, ping, ready_order, assign):
    state.settings.batching_enabled = True
    first, second, _ = cohort["riders"]
    await ping(first, 28.6107)
    first_order = await ready_order()
    replay = await assign(first_order, first)
    await ping(second)
    await assign(await ready_order(), second)
    await client.post(f"/api/riders/{first['id']}/offline", headers=bearer(first))
    assert (await client.post(replay, headers=bearer(first))).json()["order_id"] == first_order[
        "id"
    ]
    assert (await state.db.transaction(invariants))["violations"] == 0


# ADDED: A waiting order must not sit out its backoff once a nearby rider has a free slot.
@pytest.mark.parametrize("reason", ["online", "delivered", "declined"])
async def test_free_rider_ends_backoff(
    reason, client, state, clock, cohort, ping, ready_order, assign
):
    from app.modules.orders.repository import get
    from app.modules.tracking.hub import relay
    from app.modules.tracking.repository import unpublished

    async def due(order):
        row = await state.db.transaction(lambda s: get(s, UUID(order["id"])))
        return row.next_dispatch_at <= clock.now()

    async def settle():
        while await state.db.transaction(unpublished):
            await relay(state.db, state.redis, clock)
        await queue.wake(state.db, state.redis, clock, state.settings)

    # Other tests leave orders at the default point, so use a separate neighbourhood.
    point = {"lat": 10 + uuid4().int % 10**6 / 10**5, "lng": 20.0}
    body = {"riders": 1, "restaurants": 1, "customers": 1, "near": point, "rider_capacity": 1}
    cohort.update((await client.post("/api/eval/actors", json=body)).json())
    rider = cohort["riders"][0]
    if reason != "online":
        await ping(rider, **point)
        first = await ready_order()
        accept = await assign(first, rider, accept=reason == "delivered")
    waiting = await ready_order()
    # ADDED: Even a five-minute retry can be brought forward by real supply.
    for attempt in range(9):
        await dispatch(state.db, state.redis, clock, state.settings, UUID(waiting["id"]), attempt)
    row = await state.db.transaction(lambda s: get(s, UUID(waiting["id"])))
    assert (row.next_dispatch_at - clock.now()).total_seconds() == 300
    await settle()
    # A rider without a free slot, or no rider at all, must leave the backoff alone.
    assert not await due(waiting)

    if reason == "online":
        await ping(rider, point["lat"] + 1, point["lng"])
        await settle()
        assert not await due(waiting)
        await client.post(f"/api/riders/{rider['id']}/offline", headers=bearer(rider))
        await ping(rider, **point)
    elif reason == "delivered":
        for status in ("PICKED_UP", "DELIVERED"):
            result = await client.post(
                f"/api/orders/{first['id']}/status", json={"status": status}, headers=bearer(rider)
            )
            assert result.status_code == 200
    else:
        url = accept.replace("/accept", "/decline")
        assert (await client.post(url, headers=bearer(rider))).status_code == 200
    await settle()
    assert await due(waiting)


async def test_one_rider_wakes_only_five_waiting_orders(
    client, cohort, ping, ready_order, state, clock
):
    from app.modules.orders.repository import by_ids

    point = {"lat": -61.45, "lng": 80}
    seed = {"riders": 1, "restaurants": 1, "customers": 1, "near": point, "rider_capacity": 2}
    cohort.update((await client.post("/api/eval/actors", json=seed)).json())
    ids = [UUID((await ready_order())["id"]) for _ in range(6)]
    for uid in ids:
        await dispatch(state.db, state.redis, clock, state.settings, uid, 0)
    await ping(cohort["riders"][0], **point)
    await queue.wake(state.db, state.redis, clock, state.settings)
    orders = await state.db.transaction(lambda s: by_ids(s, ids))
    assert sum(order.next_dispatch_at <= clock.now() for order in orders.values()) == 5
