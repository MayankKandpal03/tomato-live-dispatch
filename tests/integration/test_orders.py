# ADDED: Exercise the public contract using independent committed HTTP requests.
import asyncio
from uuid import uuid4

from conftest import bearer

from app.modules.orders.pricing import fee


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


async def test_plus_activation_and_expiry(client, clock):
    data = {
        "name": "User",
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
