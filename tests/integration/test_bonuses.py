# ADDED: Independent feature flags share the ordinary dispatch and delivery flow.
import asyncio
from uuid import UUID, uuid4

from conftest import bearer
from sqlalchemy import event

from app.modules.admin.repository import invariants
from app.modules.dispatch.matcher import dispatch
from app.modules.dispatch.routing import zones


async def move_shop(client, cohort, lat):
    response = await client.post(
        "/api/eval/actors",
        json={
            "near": {"lat": lat, "lng": 77.2},
            "riders": 0,
            "customers": 0,
            "restaurants": 1,
            "rider_capacity": 2,
        },
    )
    cohort["restaurants"][0] = response.json()["restaurants"][0]


async def test_batch_eta_and_page_follow_accepted_pickups(
    client, cohort, ready_order, assign, state, ping, monkeypatch
):
    from unittest.mock import Mock

    state.settings.batching_enabled = True
    rider = cohort["riders"][0]
    customer = bearer(cohort["customers"][0])
    await ping(rider)
    first = await ready_order(drop={"lat": 28.61, "lng": 77.2})
    await assign(first, rider)
    await move_shop(client, cohort, 28.612)
    second = await ready_order(drop={"lat": 28.609, "lng": 77.2})
    await assign(second, rider)
    await ping(rider, 28.612)
    denied = await client.post(
        f"/api/orders/{second['id']}/status", headers=bearer(rider), json={"status": "PICKED_UP"}
    )
    assert denied.status_code == 409 and denied.json()["error"]["code"] == "ROUTE_OUT_OF_ORDER"
    detail = (await client.get("/api/orders/" + first["id"], headers=customer)).json()
    # From B, travel B -> A -> B -> A, with two pickup waits and one handover.
    assert detail["eta_seconds"] == 322
    assert detail["pickups_before_you"] == 2
    route = f"/api/riders/{rider['id']}/route"
    assert (await client.get(route, headers=customer)).status_code == 403
    stops = (await client.get(route, headers=bearer(rider))).json()
    assert [(s["kind"], s["order_id"]) for s in stops] == [
        ("pickup", first["id"]),
        ("pickup", second["id"]),
        ("drop", first["id"]),
        ("drop", second["id"]),
    ]
    assert stops[2]["eta_seconds"] == detail["eta_seconds"]
    assert stops[2]["distance_m"] == detail["remaining_m"] > 600
    pipeline = Mock(wraps=state.redis.pipeline)
    monkeypatch.setattr(state.redis, "pipeline", pipeline)
    statements = []
    event.listen(
        state.db.engine.sync_engine, "before_cursor_execute", lambda *args: statements.append(args)
    )
    page = (await client.get("/api/orders", headers=customer)).json()["items"]
    assert detail in page and len(page) == 2
    pipeline.assert_called_once()
    assert len(statements) == 2  # Page plus pickup decisions. Both partners are already present.
    item = (await client.get("/api/orders?limit=1", headers=customer)).json()["items"][0]
    assert item == page[0]


async def test_batch_keeps_offered_surge_radius(client, cohort, ready_order, assign, state, ping):
    state.settings.surge_enabled = state.settings.batching_enabled = True
    rider = cohort["riders"][0]
    await move_shop(client, cohort, 24.11)
    await ping(rider, 24.165)
    orders = [await ready_order(drop={"lat": 24.11, "lng": 77.2}) for _ in range(3)]
    try:
        await assign(orders[0], rider)
        await assign(orders[1], rider)
        result = await client.get("/api/orders/" + orders[1]["id"], headers=bearer(rider))
        assert result.json()["batched"]
    finally:
        for order in orders:
            await client.post(
                f"/api/orders/{order['id']}/status",
                headers=bearer(cohort["restaurants"][0]),
                json={"status": "CANCELLED"},
            )


async def test_rate_bucket_refills(client, clock, cohort, state):
    async def ask():
        return await client.post(
            "/api/support/ask", headers=bearer(cohort["customers"][0]), json={"question": "hello"}
        )

    results = await asyncio.gather(*(ask() for _ in range(11)))
    assert sorted(row.status_code for row in results) == [200] * 10 + [429]
    denied = next(row for row in results if row.status_code == 429)
    assert denied.headers["Retry-After"] == "6" and denied.headers["X-RateLimit-Remaining"] == "0"
    clock.advance(6)
    assert (await ask()).status_code == 200
    state.settings.rate_limit_enabled = False
    assert (await ask()).status_code == 200


async def test_surge_radius_without_extra_charge(state, cohort, ready_order, ping, client):
    rider = cohort["riders"][0]
    await ping(rider, 28.665, 77.2)
    first = await ready_order()
    second = await ready_order()

    async def match(order):
        await dispatch(state.db, state.redis, state.clock, state.settings, UUID(order["id"]), 0)

    await match(first)
    path = f"/api/riders/{rider['id']}/offers"
    assert (await client.get(path, headers=bearer(rider))).json()["offers"] == []
    state.settings.surge_enabled = True
    await match(second)
    assert (await client.get(path, headers=bearer(rider))).json()["offers"][0][
        "order_id"
    ] == second["id"]
    assert any(
        item["restaurant_id"] == second["restaurant_id"] and item["level"] == "surge"
        for item in await zones(state.redis)
    )
    current = await client.get(
        "/api/orders/" + second["id"], headers=bearer(cohort["customers"][0])
    )
    assert current.json()["total"] == second["total"]


async def test_batched_delivery_and_reviews(client, state, cohort, ready_order, ping):
    state.settings.batching_enabled = True
    first, second, _ = cohort["riders"]
    customer, other = cohort["customers"]
    await ping(first, 28.6107, 77.2)

    async def assign():
        item = await ready_order(drop={"lat": 28.615, "lng": 77.2})
        await dispatch(state.db, state.redis, state.clock, state.settings, UUID(item["id"]), 0)
        path = f"/api/riders/{first['id']}/offers"
        offer = (await client.get(path, headers=bearer(first))).json()["offers"][0]
        response = await client.post(
            path + "/" + offer["offer_id"] + "/accept", headers=bearer(first)
        )
        assert response.status_code == 200
        return "/api/orders/" + item["id"]

    a = await assign()
    await ping(second, 28.611)
    b = await assign()

    async def read(path):
        return (await client.get(path, headers=bearer(customer))).json()

    left, right = await read(a), await read(b)
    assert left["batched"] and right["batched"] and right["stops_before_you"] == 1
    assert right["eta_seconds"] > left["eta_seconds"]

    async def review(kind="rider", **kwargs):
        return await client.post(
            a + "/reviews",
            headers=bearer(customer),
            json={"kind": kind, "stars": 5, "comment": " Good ", **kwargs},
        )

    assert (await review()).status_code == 409
    # UPDATED: Both pickups precede the first drop. Each status must still succeed.
    for status in ("PICKED_UP", "DELIVERED"):
        for path in (a, b):
            response = await client.post(
                path + "/status",
                headers=bearer(first),
                json={"status": status},
            )
            assert response.status_code == 200
            if status == "DELIVERED":
                assert not (await read(b))["batched"]
            else:
                assert (await read(b))["batched"]
    assert (await state.db.transaction(invariants))["violations"] == 0
    assert (await review(target_id=second["id"])).status_code == 422
    assert (await review(stars=True)).status_code == 422
    assert (await review(comment="bad\0text")).status_code == 422
    responses = await asyncio.gather(review(), review())
    assert sorted(r.status_code for r in responses) == [201, 409]
    assert (await review("restaurant", stars=4)).status_code == 201
    path = f"/api/riders/{first['id']}/rating"
    assert await read(path) == {"count": 1, "average": 5.0}
    assert (await client.get(path, headers=bearer(other))).status_code == 403
    assert (await read(f"/api/restaurants/{left['restaurant_id']}/rating"))["average"] == 4
    feedback = (await client.get(a + "/reviews", headers=bearer(first))).json()
    assert len(feedback) == 1 and feedback[0]["comment"] == "Good"


async def test_pickup_invalidates_second_batch_offer(client, state, cohort, ready_order, ping):
    state.settings.batching_enabled = True
    state.settings.surge_enabled = True
    rider = cohort["riders"][0]
    await ping(rider)
    path = f"/api/riders/{rider['id']}/offers"

    async def offer():
        order = await ready_order()
        await dispatch(state.db, state.redis, state.clock, state.settings, UUID(order["id"]), 0)
        pending = (await client.get(path, headers=bearer(rider))).json()["offers"]
        return order["id"], path + "/" + pending[0]["offer_id"] + "/accept"

    first, accept = await offer()
    assert (await client.post(accept, headers=bearer(rider))).status_code == 200
    second, accept = await offer()
    result = await client.post(
        f"/api/orders/{first}/status", headers=bearer(rider), json={"status": "PICKED_UP"}
    )
    assert result.status_code == 200
    assert (await client.post(accept, headers=bearer(rider))).status_code == 409
    view = await client.get("/api/orders/" + second, headers=bearer(cohort["customers"][0]))
    assert view.json()["rider_id"] is None
    assert (await state.db.transaction(invariants))["violations"] == 0


async def test_batch_rider_moves_away(client, state, cohort, ready_order, assign, ping):
    state.settings.batching_enabled = True
    rider, other, _ = cohort["riders"]
    await ping(rider, 28.6107)
    first = await ready_order()
    await assign(first, rider)
    await ping(other, 28.611)
    for lat in (28.615, 28.70):
        second = await ready_order()
        url = await assign(second, rider, accept=False)
        await ping(rider, lat)
        response = await client.post(url, headers=bearer(rider))
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "ORDER_UNAVAILABLE"
        assert (await state.db.transaction(invariants))["violations"] == 0
        await ping(rider, 28.6107)


async def test_batch_delivery_order(client, state, cohort, ready_order, assign, ping):
    state.settings.batching_enabled = True
    rider = cohort["riders"][0]
    await ping(rider)
    a = await ready_order(drop={"lat": 28.61, "lng": 77.21})
    b = await ready_order(drop={"lat": 28.61, "lng": 77.211})
    await assign(a, rider)
    await assign(b, rider)

    async def stage(o, status):
        r = await client.post(
            f"/api/orders/{o['id']}/status",
            headers=bearer(rider),
            json={"status": status},
        )
        return r.status_code

    assert await stage(b, "PICKED_UP") == 409
    assert await stage(a, "PICKED_UP") == 200
    assert await stage(a, "DELIVERED") == 409
    assert await stage(b, "PICKED_UP") == 200
    await ping(rider, 28.615, 77.211)
    h = bearer(cohort["customers"][0])
    detail = (await client.get("/api/orders/" + b["id"], headers=h)).json()
    answer = (
        await client.post(
            "/api/support/ask",
            headers=h,
            json={"order_id": b["id"], "question": "Where is my order?"},
        )
    ).json()
    assert detail["stops_before_you"] == 1
    assert detail["eta_seconds"] == answer["eta_seconds"]
    assert await stage(b, "DELIVERED") == 409
    assert await stage(a, "DELIVERED") == 200
    assert await stage(b, "DELIVERED") == 200
    assert (await state.db.transaction(invariants))["violations"] == 0


async def test_zone_counts_same_area(client, state, cohort, place, pay, ping, clock):
    from app.modules.dispatch import routing
    from app.modules.orders.models import Order

    point = {"lat": 27.32, "lng": 77.2}
    actors = (
        await client.post(
            "/api/eval/actors",
            json={
                "near": point,
                "restaurants": 2,
                "customers": 0,
                "riders": 1,
                "rider_capacity": 2,
            },
        )
    ).json()
    rider = actors["riders"][0]
    await ping(rider, **point)
    created = []
    shops = actors["restaurants"]
    for shop in [shops[0], shops[1], shops[1], shops[1]]:
        item = await place(restaurant_id=shop["id"], drop=point)
        await pay(item)
        for status in ("ACCEPTED", "READY"):
            response = await client.post(
                "/api/orders/" + item["id"] + "/status",
                headers=bearer(shop),
                json={"status": status},
            )
            assert response.status_code == 200
        created.append((item, shop))
        if shop == shops[0]:
            uid = UUID(item["id"])
    order = await state.db.transaction(lambda s: s.get(Order, uid))
    assert await routing.zone(state.db, state.redis, order, clock.now(), state.settings) == "surge"
    zone = next(z for z in await zones(state.redis) if z["restaurant_id"] == shops[0]["id"])
    for item, shop in created:
        await client.post(
            "/api/orders/" + item["id"] + "/status",
            headers=bearer(shop),
            json={"status": "CANCELLED"},
        )
    await state.redis.zrem("riders:geo", rider["id"])
    assert (zone["waiting"], zone["free_slots"]) == (4, 2)


async def test_surge_waits_for_closer_order(client, state, cohort, ready_order, ping, monkeypatch):
    from app.modules.dispatch import queue
    from app.modules.orders.models import Order

    state.settings.surge_enabled = True
    monkeypatch.setattr(queue, "STREAM", "test:" + str(uuid4()))
    rider = cohort["riders"][0]
    await ping(rider)
    orders = [await ready_order() for _ in range(3)]
    async with state.db.sessions.begin() as session:
        for i, o in enumerate(orders):
            row = await session.get(Order, UUID(o["id"]))
            row.pickup_lat = 28.61 + (0.015, 0.005, 0.001)[i]
    await state.redis.delete(queue.STREAM)
    await state.redis.xgroup_create(queue.STREAM, queue.GROUP, id="0", mkstream=True)

    async def wake(o):
        await queue.enqueue(state.redis, UUID(o["id"]), 0)

    await wake(orders[0])
    task = asyncio.create_task(queue.consume(state.db, state.redis, state.clock, state.settings))
    await asyncio.sleep(0.08)
    await wake(orders[1])
    await wake(orders[2])
    await task
    result = await client.get("/api/riders/" + rider["id"] + "/offers", headers=bearer(rider))
    assert [o["order_id"] for o in result.json()["offers"]] == [orders[2]["id"], orders[1]["id"]]
    await state.redis.delete(queue.STREAM)


# ADDED: A normal pickup should pay for only one zone lookup.
async def test_normal_zone_checked_once(state, cohort, ready_order, ping, monkeypatch):
    from unittest.mock import AsyncMock

    from app.modules.dispatch import queue, repository, routing

    monkeypatch.setattr(queue, "STREAM", "test:" + str(uuid4()))
    zone = AsyncMock(return_value="normal")
    monkeypatch.setattr(routing, "zone", zone)
    state.settings.surge_enabled = True
    await ping(cohort["riders"][0])
    await queue.consume(state.db, state.redis, state.clock, state.settings)
    uid = UUID((await ready_order())["id"])
    await queue.consume(state.db, state.redis, state.clock, state.settings)
    zone.assert_awaited_once()
    assert await state.db.transaction(lambda s: repository.pending(s, uid))
    assert (await state.db.transaction(invariants))["violations"] == 0
    await state.redis.delete(queue.STREAM)


# ADDED: One reservation must not shrink the radius of its own matching window.
async def test_surge_keeps_both_slots(client, state, cohort, ready_order, ping, monkeypatch):
    from app.modules.dispatch import queue
    from app.modules.orders.models import Order

    monkeypatch.setattr(queue, "STREAM", "test:" + str(uuid4()))
    state.settings.surge_enabled = state.settings.batching_enabled = True
    state.settings.worker_concurrency = 2
    rider = cohort["riders"][0]
    await ping(rider, 26.665, 77.2)
    ids = {UUID((await ready_order())["id"]) for _ in range(2)}
    async with state.db.sessions.begin() as session:
        for uid in ids:
            row = await session.get(Order, uid)
            row.pickup_lat = 26.61
    await state.redis.xgroup_create(queue.STREAM, queue.GROUP, id="0", mkstream=True)
    for uid in ids:
        await queue.enqueue(state.redis, uid, 0)
    await queue.consume(state.db, state.redis, state.clock, state.settings)
    result = await client.get("/api/riders/" + rider["id"] + "/offers", headers=bearer(rider))
    assert {UUID(o["order_id"]) for o in result.json()["offers"]} == ids
    assert (await state.db.transaction(invariants))["violations"] == 0
    await state.redis.delete(queue.STREAM)


async def test_completed_batch_evidence(client, state, cohort, ready_order, ping, clock, assign):
    from app.modules.support import jobs, repository

    state.settings.batching_enabled = True
    rider = cohort["riders"][0]
    await ping(rider)
    a, b = await ready_order(), await ready_order()
    for order in (a, b):
        await assign(order, rider)
    for o, status in ((a, "PICKED_UP"), (b, "PICKED_UP"), (a, "DELIVERED")):
        res = await client.post(
            "/api/orders/" + o["id"] + "/status",
            headers=bearer(rider),
            json={"status": status},
        )
        assert res.status_code == 200
    clock.advance(3600)
    await jobs.scan(state.db, state.redis, state.settings, clock.now())
    rows = await state.db.transaction(lambda s: repository.summary(s, clock.now()))
    assert "BATCH_DETOUR" in next(row.evidence for row in rows if str(row.order_id) == b["id"])
