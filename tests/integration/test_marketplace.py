import asyncio
from uuid import UUID, uuid4

import pytest
from conftest import bearer

from app.modules.admin.repository import invariants
from app.modules.dispatch.matcher import dispatch
from app.modules.orders import otp
from app.modules.orders.service import cleanup


async def account(client, role, **fields):
    data = dict(
        name="Test account",
        phone="9876543210",
        email=f"{uuid4()}@example.com",
        role=role,
        password=uuid4().hex,
    )
    profile = {
        "customer": dict(age=30, address="14 Market Road", home_lat=12.5, home_lng=77.2),
        "restaurant": dict(
            owner_name="Min",
            address="8 Market Road",
            lat=12.51,
            lng=77.2,
            description="Local meals",
            cuisine="Indian",
            opens_at="16:00",
            closes_at="16:01",
        ),
        "rider": dict(vehicle="Scooter", age=24, max_load_g=1000),
    }[role]
    created = await client.post("/api/auth/register", json=data | profile | fields)
    assert created.status_code == 201, created.text
    token = await client.post("/api/auth/login", json=data)
    return {"id": created.json()["id"], "token": token.json()["access_token"]}


@pytest.fixture
async def market(client):
    kitchen = await account(client, "restaurant")
    customer = await account(client, "customer")
    path = f"/api/restaurants/{kitchen['id']}/menu"
    assert (await client.get(path, headers=bearer(customer))).status_code == 404
    dishes = []
    for i in range(5):
        data = dict(
            name=f"Roll {i}",
            description="Fresh",
            daily_quantity=i + 1,
            portion_size=0.6,
            unit="kg",
            price=15000,
        )
        res = await client.post("/api/restaurants/menu", headers=bearer(kitchen), json=data)
        assert res.status_code == 201, res.text
        dishes.append(res.json())
        if i == 3:
            assert (await client.get(path, headers=bearer(customer))).status_code == 404
            duplicate = await client.post(
                "/api/restaurants/menu",
                headers=bearer(kitchen),
                json=data | {"name": "  ROLL   3 "},
            )
            assert duplicate.status_code == 409
    return kitchen, customer, dishes, path


def basket(kitchen, dish, qty=1):
    return {
        "restaurant_id": kitchen["id"],
        "items": [
            {"dish_id": dish["id"], "price": dish["price"], "name": dish["name"], "quantity": qty}
        ],
    }


async def buy(client, who, body, key=None):
    return await client.post(
        "/api/orders", headers=bearer(who) | {"Idempotency-Key": key or str(uuid4())}, json=body
    )


async def test_discovery_checkout_stock_race(client, market, pay, clock, state):
    kitchen, customer, dishes, path = market
    other = await account(client, "customer")
    distant = await account(client, "customer", home_lat=13.0)
    shops = await client.get("/api/restaurants?limit=100", headers=bearer(customer))
    assert shops.status_code == 200, shops.text
    assert kitchen["id"] in [s["id"] for s in shops.json()]
    first = dishes[0]
    body = basket(kitchen, first)
    assert (await client.get(path, headers=bearer(distant))).status_code == 422
    assert (
        await buy(client, distant, body | {"drop": {"lat": 12.51, "lng": 77.2}})
    ).status_code == 422
    assert (await buy(client, customer, basket(kitchen, first | {"price": 1}))).status_code == 409
    assert (await buy(client, customer, body | {"items": body["items"] * 2})).status_code == 422
    users = [customer, other]
    results = await asyncio.gather(*(buy(client, u, body, "one") for u in users))
    assert sorted(r.status_code for r in results) == [201, 409]
    i = next(j for j, r in enumerate(results) if r.status_code == 201)
    order = results[i].json()
    assert order["load_g"] == 600 and order["total"] == 18000
    assert (await buy(client, users[i], body, "one")).json() == order
    assert not (await client.get("/api/orders", headers=bearer(kitchen))).json()["items"]

    async def stock():
        return (await client.get(path, headers=bearer(customer))).json()[0]

    assert not (await stock())["orderable"]
    assert (await pay(order, event_type="payment.failed")).status_code == 200
    assert (await stock())["remaining"] == 1
    expired = (await buy(client, customer, body)).json()
    clock.advance(900)
    await cleanup(state.db, clock.now(), state.settings)
    assert (await stock())["remaining"] == 1
    await pay(expired)
    assert (await stock())["remaining"] == 1
    confirmed = (await buy(client, other, body)).json()
    await pay(confirmed)
    assert (await stock())["remaining"] == 0
    update = "/api/restaurants/menu/" + first["id"]
    assert (await client.post(update, headers=bearer(customer), json=first)).status_code == 403
    assert (
        await client.post(update, headers=bearer(kitchen), json=first | {"daily_quantity": 3})
    ).json()["remaining"] == 2
    clock.advance(86400)
    assert (await stock())["remaining"] == 3
    assert (await buy(client, customer, basket(kitchen, first, 3))).status_code == 201
    assert (await stock())["remaining"] == 0


async def test_weight_ready_dispatch_otp_and_release(client, market, state, ping, pay, clock):
    kitchen, customer, dishes, _ = market
    rider = await account(client, "rider")
    actor = bearer(rider)
    url = f"/api/riders/{rider['id']}"
    await ping(rider, 12.51)

    async def match(o):
        await dispatch(state.db, state.redis, state.clock, state.settings, UUID(o["id"]), 0)

    orders = [(await buy(client, customer, basket(kitchen, dishes[2]))).json() for _ in range(2)]
    await match(orders[0])
    assert (await client.get(url + "/offers/details", headers=actor)).json() == []
    for o in orders:
        await pay(o)
        for status in ("ACCEPTED", "READY"):
            await match(o)
            assert (await client.get(url + "/offers/details", headers=actor)).json() == []
            response = await client.post(
                f"/api/orders/{o['id']}/status", json={"status": status}, headers=bearer(kitchen)
            )
            assert response.status_code == 200
    await asyncio.gather(*(match(o) for o in orders))
    offers = (await client.get(url + "/offers/details", headers=actor)).json()
    assert len(offers) == 1 and offers[0]["load_g"] == 600
    accept = url + "/offers/" + offers[0]["offer_id"] + "/accept"
    assert (await client.post(accept, headers=actor)).status_code == 200
    uid = offers[0]["order_id"]
    path = "/api/orders/" + uid

    async def stage(status, who=rider, **extra):
        return await client.post(
            path + "/status", headers=bearer(who), json={"status": status, **extra}
        )

    assert (await stage("PICKED_UP")).status_code == 200

    async def code():
        return (await client.get(path + "/otp", headers=bearer(customer))).json()["otp"]

    assert await code() is None
    assert (await stage("DELIVERED")).status_code == 409
    await ping(rider, 12.50)
    await otp.scan(state.db, state.redis, clock.now())
    pin = await code()
    assert len(pin) == 6
    assert (await client.get(path + "/otp", headers=actor)).status_code == 403
    detail = (await client.get(path, headers=actor)).json()
    assert "otp" not in detail and detail["otp_ready"]
    stops = (await client.get(url + "/route", headers=actor)).json()
    assert [stop["kind"] for stop in stops] == ["drop"]
    assert stops[0]["address"] == detail["address"]
    assert (await stage("DELIVERED", otp=f"{(int(pin) + 1) % 1000000:06}")).status_code == 409
    assert (await stage("DELIVERED", otp=pin)).status_code == 200
    assert (await stage("DELIVERED", otp=pin)).status_code == 409
    assert await code() is None
    profile = (await client.get("/api/auth/me", headers=actor)).json()
    assert profile["active_orders"] == profile["load_g"] == 0
    assert (await state.db.transaction(invariants))["violations"] == 0
    await client.post(url + "/offline", headers=actor)


async def test_address_change_preserves_orders(client, market):
    kitchen, customer, dishes = market[:3]
    url = "/api/auth/address"
    before = await buy(client, customer, basket(kitchen, dishes[0]))
    assert before.status_code == 201
    destination = dict(address="77 New Road", lat=13.51, lng=77.2)
    assert (await client.post(url, headers=bearer(kitchen), json=destination)).status_code == 403
    response = await client.post(url, headers=bearer(customer), json=destination)
    assert response.json() == destination
    profile = (await client.get("/api/auth/me", headers=bearer(customer))).json()
    assert profile["home"] == {"lat": 13.51, "lng": 77.2}
    assert profile["address"] == "77 New Road"
    assert (await buy(client, customer, basket(kitchen, dishes[0]))).status_code == 422
    order = await client.get("/api/orders/" + before.json()["id"], headers=bearer(customer))
    assert order.json()["address"] == "14 Market Road"
    assert order.json()["drop"] == {"lat": 12.5, "lng": 77.2}


async def test_menu_edits_keep_stock_and_receipt(client, market):
    kitchen, customer, dishes, path = market
    dish = dishes[0]
    owner = bearer(kitchen)
    target = "/api/restaurants/menu/" + dish["id"]
    assert (await client.delete(target, headers=bearer(customer))).status_code == 403
    assert (await client.patch(target, json={"held": 4}, headers=owner)).status_code == 422
    change = await client.patch(target, json={"price": 12300}, headers=owner)
    assert change.json()["remaining"] == 1
    body = {"restaurant_id": kitchen["id"], "items": [{"dish_id": dish["id"], "qty": 1}]}
    preview = await client.post("/api/orders/quote", headers=bearer(customer), json=body)
    shops = (await client.get("/api/restaurants?limit=100", headers=bearer(customer))).json()
    shop = next(s for s in shops if s["id"] == kitchen["id"])
    assert preview.json()["delivery_fee"] == shop["delivery_fee"] == 3000
    created = await buy(client, customer, body, "short")
    assert created.status_code == 201, created.text
    assert created.json()["items"][0]["price"] == 12300
    assert created.json()["items"][0]["name"] == dish["name"]
    assert (await client.delete(target, headers=owner)).status_code == 409
    assert (
        await client.patch(target, json={"daily_quantity": 0}, headers=owner)
    ).status_code == 409
    assert (await client.patch(target, json={"price": 5}, headers=owner)).status_code == 200
    assert (await buy(client, customer, body, "short")).json() == created.json()
    changed = await client.delete("/api/restaurants/menu/" + dishes[1]["id"], headers=owner)
    assert changed.status_code == 204
    assert (await client.get(path, headers=bearer(customer))).status_code == 404


async def test_unpaired_rider_route_is_private(client, cohort, ping, ready_order, assign):
    rider, stranger, _ = cohort["riders"]
    await ping(rider)
    far = await ready_order(drop={"lat": 28.65, "lng": 77.2})
    near = await ready_order(drop={"lat": 28.62, "lng": 77.2})
    await assign(far, rider)
    await assign(near, rider)
    path = f"/api/riders/{rider['id']}/route"
    assert (await client.get(path, headers=bearer(stranger))).status_code == 403
    stops = (await client.get(path, headers=bearer(rider))).json()
    assert [s["kind"] for s in stops] == ["pickup", "pickup", "drop", "drop"]
    assert [s["order_id"] for s in stops[2:]] == [near["id"], far["id"]]
    assert stops[-1]["distance_m"] > stops[-2]["distance_m"]
    view = await client.get("/api/orders/" + far["id"], headers=bearer(cohort["customers"][0]))
    assert view.json()["eta_seconds"] == stops[-1]["eta_seconds"]
    assert view.json()["stops_before_you"] == 1 and not view.json()["batched"]
    assert near["id"] not in view.text
    await client.post(f"/api/riders/{rider['id']}/offline", headers=bearer(rider))
    assert (await client.get(path, headers=bearer(rider))).json() == []


async def test_profile_permissions_and_reservation_limits(client, market, ping, pay, state):
    kitchen, customer, dishes, _ = market
    rider = await account(client, "rider")
    path = "/api/auth/me"
    for bad in ({"role": "admin"}, {"vehicle": "Bike"}, {"phone": None}, {"lng": 22}, {}):
        assert (await client.patch(path, json=bad, headers=bearer(customer))).status_code == 422
    update = {
        "phone": "+91 (98765) 43210",
        "vehicle_type": "scooter",
        "vehicle_number": "AB-123",
        "max_load_kg": 2,
    }
    info = (await client.patch(path, json=update, headers=bearer(rider))).json()
    assert info["max_load_g"] == 2000 and info["phone"] == "+919876543210"
    assert info["vehicle"] == "scooter AB-123" and "password_hash" not in info
    order = (await buy(client, customer, basket(kitchen, dishes[1]))).json()
    await pay(order)
    for status in ("ACCEPTED", "READY"):
        await client.post(
            f"/api/orders/{order['id']}/status", headers=bearer(kitchen), json={"status": status}
        )
    await ping(rider, 12.51)
    await dispatch(state.db, state.redis, state.clock, state.settings, UUID(order["id"]), 0)
    denied = await client.patch(path, headers=bearer(rider), json={"max_load_g": 599})
    assert denied.status_code == 409
    assert (await client.get(path, headers=bearer(rider))).json()["max_load_g"] == 2000
    await client.post(f"/api/riders/{rider['id']}/offline", headers=bearer(rider))


async def test_geocode_opt_in_cache_and_pin(client, state, monkeypatch):
    from pydantic import AnyHttpUrl

    from app.core import geocode
    from app.modules.auth.schemas import Register

    path = "/api/auth/geocode"
    assert (await client.get(path, params={"q": "Delhi"})).status_code == 503
    assert (await client.get(path, params={"lat": 0})).status_code == 422
    state.settings.geocoder_url = AnyHttpUrl(f"https://example.com/{uuid4()}")
    calls = []

    async def fetch(settings, route, params):
        calls.append((route, params))
        return [geocode.Place(label="New Delhi", lat=28.63, lng=77.22)]

    monkeypatch.setattr(geocode, "fetch", fetch)
    data = Register.model_json_schema()["examples"][0]
    data.pop("home_lat")
    data.pop("home_lng")
    data["address"] = {
        "line1": "Flat 2",
        "area": "Janpath",
        "city": "New Delhi",
        "state": "Delhi",
        "pincode": "110001",
    }
    data["email"] = f"{uuid4()}@example.com"
    assert (await client.post("/api/auth/register", json=data)).status_code == 201
    login = await client.post("/api/auth/login", json=data)
    headers = bearer({"token": login.json()["access_token"]})
    me = (await client.get("/api/auth/me", headers=headers)).json()
    assert me["home"] == {"lat": 28.63, "lng": 77.22}
    assert (await client.get(path, params={"q": me["address"]})).json()[0]["lat"] == 28.63
    change = {"lat": 12.51, "lng": 77.2, "address": "34 Market Road"}
    saved = await client.patch("/api/auth/me", headers=headers, json=change)
    assert saved.json()["home"]["lat"] == 12.51 and len(calls) == 1
    assert (await client.get(path, params=me["home"])).json()[0]["label"] == "New Delhi"
    assert [route for route, _ in calls] == ["/search", "/reverse"]
