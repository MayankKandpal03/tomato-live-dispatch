# ADDED: Exercise the public contract using independent committed HTTP requests.
import asyncio
from uuid import uuid4

from conftest import bearer

from app.modules.orders.pricing import fee


async def test_status_hides_foreign_order_state(client, cohort, place):
    order = await place()
    path = f"/api/orders/{order['id']}/status"
    for stranger in (cohort["customers"][1], cohort["restaurants"][1], cohort["riders"][0]):
        for target in ("CANCELLED", "READY"):
            res = await client.post(path, headers=bearer(stranger), json={"status": target})
            assert res.status_code == 403
            assert res.json()["error"]["details"] == {}
    owner = bearer(cohort["customers"][0])
    res = await client.post(path, headers=owner, json={"status": "READY"})
    assert res.status_code == 409 and res.json()["error"]["details"] == {"current": "PLACED"}


async def test_database_input_limits(client, cohort, place):
    user = bearer(cohort["customers"][0])
    item = {"name": "Roll", "quantity": 1, "price": 100}
    body = {"restaurant_id": cohort["restaurants"][0]["id"], "items": [item]}
    for fields in ({"address": "\0"}, {"note": "a\0b"}, {"items": [item | {"name": "a\0"}]}):
        res = await client.post(
            "/api/orders", headers=user | {"Idempotency-Key": str(uuid4())}, json=body | fields
        )
        assert res.status_code == 422 and res.json()["error"]["code"] == "VALIDATION_ERROR"
    order = await place()
    res = await client.post(
        f"/api/orders/{order['id']}/status",
        headers=user,
        json={"status": "CANCELLED", "reason": "bad\0text"},
    )
    assert res.status_code == 422
    shop = dict(
        role="restaurant",
        email=f"{uuid4()}@example.com",
        name="Cafe",
        password=uuid4().hex,
        lat=10,
        lng=20,
        avg_prep_minutes=2**31,
    )
    assert (await client.post("/api/auth/register", json=shop)).status_code == 422
    assert (await client.get(f"/api/restaurants?offset={2**63}", headers=user)).status_code == 422


def test_distance_boundaries():
    cases = [5000, 5001, 6000, 6001]
    assert [fee(m, True) for m in cases] == [0, 1000, 1000, 2000]
    assert [fee(m, False) for m in cases] == [3000, 4000, 4000, 5000]


async def test_create_race_and_status(client, cohort):
    url = "/api/orders"
    h = bearer(cohort["customers"][0])
    shop = bearer(cohort["restaurants"][0])
    stranger = bearer(cohort["customers"][1])
    body = {
        "restaurant_id": cohort["restaurants"][0]["id"],
        "total": 1,
        "items": [{"name": "Roll", "qty": 2, "unit_price": 18000}],
    }
    assert (await client.post(url, json=body, headers=h)).status_code == 400
    assert (await client.post(url + "/quote", json=body, headers=shop)).status_code == 403
    preview = await client.post(url + "/quote", json=body, headers=h)
    assert preview.json()["total"] == 36000
    h["Idempotency-Key"] = "one"
    changed = await client.post(url, headers=h, json=body | {"expected_total": 3})
    assert changed.status_code == 409
    rows = await asyncio.gather(*(client.post(url, headers=h, json=body) for _ in range(20)))
    assert {r.status_code for r in rows} == {201}
    assert len({r.json()["id"] for r in rows}) == 1
    assert sum(r.headers.get("Idempotent-Replayed") == "true" for r in rows) == 19
    original = rows[0].json()
    assert original["eta_seconds"] is None and original["total"] == 36000
    path = url + "/" + original["id"]
    assert (await client.get(path, headers=stranger)).status_code == 404
    assert (await client.get(path, headers=shop)).json()["eta_seconds"] >= 30
    assert (await client.post(url, headers=h, json=body | {"note": "different"})).status_code == 422
    assert (await client.get(path + "/cancellation-policy", headers=h)).json()["allowed"]
    for status in ("READY", "PLACED", "ACCEPTED"):
        r = await client.post(path + "/status", headers=shop, json={"status": status})
        assert r.status_code == 409
        if status == "ACCEPTED":
            assert r.json()["error"]["code"] == "PAYMENT_REQUIRED"
    r = await client.post(path + "/status", headers=h, json={"status": "CANCELLED"})
    assert r.json()["status"] == "CANCELLED"
    body["items"] = [{"name": "Roll", "quantity": 2, "price": 18000}]
    assert (await client.post(url, headers=h, json=body)).json() == original
    assert len((await client.get(url, headers=h)).json()["items"]) == 1
    assert (await client.get(url + "?cursor=broken", headers=h)).status_code == 422
    assert (
        await client.post(url, headers=stranger | {"Idempotency-Key": "one"}, json=body)
    ).status_code == 201


# ADDED: Race on PostgreSQL even when API processes do not share an in-flight task.
async def test_expired_receipt_renewed_once(state, cohort, clock):
    from starlette.datastructures import State

    from app.core.security import decode
    from app.modules.orders.schemas import OrderInput
    from app.modules.orders.service import create

    actor = decode(state.settings, cohort["customers"][0]["token"])
    data = OrderInput.model_validate(
        {
            "restaurant_id": cohort["restaurants"][0]["id"],
            "items": [{"name": "Roll", "quantity": 1, "price": 100}],
        }
    )
    first, replay = await create(state, actor, data, "renew")
    assert not replay
    clock.advance(48 * 60 * 60)

    async def checkout():
        other = State(dict(db=state.db, clock=clock, settings=state.settings, checkouts={}))
        return await create(other, actor, data, "renew")

    results = await asyncio.gather(*(checkout() for _ in range(8)))
    assert len({receipt["id"] for receipt, _ in results}) == 1
    assert results[0][0]["id"] != first["id"]
    assert sum(replay for _, replay in results) == 7


async def test_plus_activation_and_expiry(client, clock):
    data = {
        "name": "User",
        "phone": "9876543210",
        "age": 30,
        "address": "12 Main Street",
        "home_lat": 28.61,
        "home_lng": 77.2,
        "role": "customer",
        "email": f"{uuid4()}@example.com",
        "password": "password",
    }
    assert (await client.post("/api/auth/register", json=data)).status_code == 201
    token = (await client.post("/api/auth/login", json=data)).json()["access_token"]
    h = {"Authorization": f"Bearer {token}"}
    url = "/api/memberships/"

    async def activate(key):
        response = await client.post(url + "activate", headers=h | {"Idempotency-Key": key})
        return response.json()["expires_at"]

    expires = await asyncio.gather(activate("a"), activate("b"))
    assert expires[0] == expires[1]
    clock.advance(30 * 86400)
    assert (await client.get(url + "me", headers=h)).json()["plan"] == "STANDARD"
    assert await activate("a") == expires[0]
    assert await activate("c") != expires[0]
