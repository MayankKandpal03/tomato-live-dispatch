# ADDED: Independent feature flags share the ordinary dispatch and delivery flow.
import asyncio
from uuid import UUID

from conftest import bearer

from app.modules.admin.repository import invariants
from app.modules.dispatch.matcher import dispatch
from app.modules.dispatch.routing import zones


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
    await ping(second)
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
    for path in (a, b):
        for status in ("PICKED_UP", "DELIVERED"):
            response = await client.post(
                path + "/status", headers=bearer(first), json={"status": status}
            )
            assert response.status_code == 200
        assert not (await read(b))["batched"]
    assert (await state.db.transaction(invariants))["violations"] == 0
    assert (await review(target_id=second["id"])).status_code == 422
    assert (await review(stars=True)).status_code == 422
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
