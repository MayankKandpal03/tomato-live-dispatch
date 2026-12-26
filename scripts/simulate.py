# ADDED: Drive the public API with independent moving riders and paid orders.
import argparse
import asyncio
import hmac
import json
import math
import os
import random
import secrets
import time
from collections import Counter
from datetime import datetime, timedelta
from uuid import uuid4

import httpx
from dotenv import load_dotenv

ORIGIN = {"lat": 28.61, "lng": 77.2}


def headers(actor):
    return {"Authorization": "Bearer " + actor["token"]}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def offer_delay(rng, fast):
    if fast:
        return 0.2
    draw = rng.random()
    if draw < 0.10:
        return None
    return 31 if draw < 0.15 else rng.uniform(0, 20)


def percentile(values, fraction):
    return round(sorted(values)[math.ceil(len(values) * fraction) - 1], 3) if values else None


def timing(rows):
    first = {}
    accepted = []
    for item in rows:
        start = datetime.fromisoformat(item["offered_at"])
        first.setdefault(
            item["order_id"], (start - datetime.fromisoformat(item["ready_at"])).total_seconds()
        )
        if item["status"] == "ACCEPTED":
            accepted.append((datetime.fromisoformat(item["responded_at"]) - start).total_seconds())
    return {
        "offered": len(first),
        "accepted": len(accepted),
        "expired": sum(item["status"] == "EXPIRED" for item in rows),
        "offer_p50_s": percentile(list(first.values()), 0.5),
        "offer_p95_s": percentile(list(first.values()), 0.95),
        "accept_p50_s": percentile(accepted, 0.5),
        "accept_p95_s": percentile(accepted, 0.95),
    }


# ADDED: Use server timestamps to separate the two-minute window from drain time.
def progress(orders, rows):
    start = min(datetime.fromisoformat(o["created_at"]) for o in orders)
    end = start + timedelta(seconds=120)
    last = max(datetime.fromisoformat(o["delivered_at"]) for o in orders)
    counts = {
        key: sum(datetime.fromisoformat(o[key + "_at"]) <= end for o in orders)
        for key in ("created", "assigned", "delivered")
    }
    counts["offered"] = len(
        {r["order_id"] for r in rows if datetime.fromisoformat(r["offered_at"]) <= end}
    )
    return {"within_120s": counts, "last_delivery_s": round((last - start).total_seconds(), 3)}


async def paid_order(client, secret, customer, shop, drop, counts, i=0, *, check_gate=False):
    fields = {
        "restaurant_id": shop["id"],
        "items": [{"name": "Roll", "price": 18000, "quantity": 1}],
        "drop": drop,
    }
    head = headers(customer) | {"Idempotency-Key": str(uuid4())}
    result = (await client.post("/api/orders", json=fields, headers=head)).raise_for_status().json()
    uid = result["id"]
    require(result["status"] == "PLACED" and result["total"] > 0, "Bad receipt")
    if check_gate:
        denied = await client.post(
            f"/api/orders/{uid}/status", headers=headers(shop), json={"status": "ACCEPTED"}
        )
        require(
            denied.status_code == 409 and denied.json()["error"]["code"] == "PAYMENT_REQUIRED",
            "Restaurant accepted an unpaid order",
        )
    if i % 20 == 0:
        retry = await client.post("/api/orders", json=fields, headers=head)
        require(retry.json() == result, "Order replay changed")
        counts["order_replays"] += 1
    body = json.dumps(
        {
            "id": str(uuid4()),
            "type": "payment.succeeded",
            "data": {"order_id": uid, "amount": result["total"]},
        }
    ).encode()
    ts = str(int(time.time()))
    sig = hmac.digest(secret, ts.encode() + b"." + body, "sha256").hex()

    async def pay(payload):
        response = await client.post(
            "/api/payments/webhook",
            content=payload,
            headers={"X-Signature": f"t={ts},v1={sig}", "Content-Type": "application/json"},
        )
        return response.status_code

    if i % 50 == 0:
        require(await pay(body + b" ") == 401, "Forged payment accepted")
        counts["forgeries_rejected"] += 1
    require(await pay(body) == 200, "Signed payment failed. Check the webhook secret")
    counts["paid"] += 1
    if i % 20 == 0:
        require(await pay(body) == 409, "Payment replay accepted")
        counts["webhook_replays"] += 1
    return result


async def seed(client, point, riders, shops, customers):
    counts = {"riders": riders, "restaurants": shops, "customers": customers}
    response = await client.post(
        "/api/eval/actors", json={**counts, "near": point, "rider_capacity": 2}
    )
    require(
        response.status_code == 200, f"POST /api/eval/actors returned HTTP {response.status_code}"
    )
    actors = response.json()
    for role, count in counts.items():
        require(len(actors[role]) == count, "Incorrect actor count")
        for actor in actors[role]:
            fields = {"id", "token"}
            if role == "riders":
                fields.add("capacity")
                require(actor["capacity"] == 2, "Incorrect rider capacity")
            require(set(actor) == fields and all(actor.values()), "Bad actor fields")
    return actors


async def handover(client, uid, customer):
    response = await client.get(f"/api/orders/{uid}/otp", headers=headers(customer))
    code = response.raise_for_status().json()["otp"]
    require(code, "Delivery code missing within 1 km")
    return code


async def check_delivery(client, secret, scenario, require_live_ai=False):
    # Keep repeat runs away from riders that are still online from previous checks.
    point = {"lat": -20 - secrets.randbelow(200000) / 10000, "lng": secrets.randbelow(150)}
    actors = await seed(client, point, 1, 1, 1)
    rider, shop, customer = (actors[role][0] for role in ("riders", "restaurants", "customers"))
    rider_path = f"/api/riders/{rider['id']}"
    location = point | {"lat": point["lat"] + 0.055} if scenario == "surge" else point
    response = await client.post(rider_path + "/location", headers=headers(rider), json=location)
    response.raise_for_status()

    async def stage(uid, actor, status):
        payload = {"status": status}
        if status == "DELIVERED":
            (
                await client.post(rider_path + "/location", headers=headers(rider), json=point)
            ).raise_for_status()
            payload["otp"] = await handover(client, uid, customer)
        response = await client.post(
            f"/api/orders/{uid}/status", headers=headers(actor), json=payload
        )
        require(response.raise_for_status().json()["status"] == status, f"Failed {status}")

    async def ready():
        order = await paid_order(client, secret, customer, shop, point, Counter(), check_gate=True)
        for status in ("ACCEPTED", "READY"):
            await stage(order["id"], shop, status)
        return order["id"]

    async def accept(ids):
        path = rider_path + "/offers"
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            response = await client.get(path, headers=headers(rider))
            for offer in response.raise_for_status().json()["offers"]:
                require(set(offer) == {"offer_id", "order_id"}, "Unexpected offer fields")
                uid = offer["order_id"]
                require(uid in ids, "Unexpected order in offer")
                url = f"{path}/{offer['offer_id']}/accept"
                result = await client.post(url, headers=headers(rider))
                require(result.raise_for_status().json()["order_id"] == uid, "Wrong assignment")
                return uid
            await asyncio.sleep(0.25)
        raise RuntimeError(f"No {scenario} offer arrived within 15 seconds")

    async def read(uid):
        response = await client.get("/api/orders/" + uid, headers=headers(customer))
        order = response.raise_for_status().json()
        require(order["rider_id"] == rider["id"] and order["id"] == uid, "Wrong rider or order")
        return order

    first = await ready()
    if scenario == "surge":
        # Two waiting pickups, no rider within 5 km. Only the wider search can succeed.
        await asyncio.sleep(1)
        response = await client.get(rider_path + "/offers", headers=headers(rider))
        require(response.raise_for_status().json() == {"offers": []}, "Normal radius exceeded")
        waiting = {first, await ready()}
        first = await accept(waiting)
        await stage((waiting - {first}).pop(), shop, "CANCELLED")
    else:
        await accept({first})
    route = [first]
    if scenario == "batch":
        second = await ready()
        await accept({second})
        route.append(second)
        for index, uid in enumerate(route):
            item = await read(uid)
            require(item["batched"] and item["stops_before_you"] == index, "Batch missing")
        early = await client.post(
            f"/api/orders/{second}/status", headers=headers(rider), json={"status": "PICKED_UP"}
        )
        require(
            early.status_code == 409 and early.json()["error"]["code"] == "ROUTE_OUT_OF_ORDER",
            "Pickup sequence was not enforced",
        )
    elif scenario == "release":
        for question in ("Where is my order?", "Why is it late?"):
            answer = await client.post(
                "/api/support/ask",
                headers=headers(customer),
                json={"order_id": first, "question": question},
            )
            facts = answer.raise_for_status().json()
            require(
                facts["order_id"] == first
                and facts["status"] == "READY"
                and facts["grounded"]
                and "get_order" in facts["tools_used"]
                and ("late" not in question or "get_delay_analysis" in facts["tools_used"]),
                "Support returned incorrect order facts",
            )
            if require_live_ai:
                require(
                    facts["fallback"] is False,
                    "Support used fallback tools instead of provider selection",
                )
            print(f"Support {question} fallback={facts['fallback']}")
        async with client.stream(
            "GET", f"/api/orders/{first}/track", headers=headers(customer)
        ) as stream:
            stream.raise_for_status()
            lines = stream.aiter_lines()
            require(await anext(lines) == "event: snapshot", "Tracking snapshot missing")
            data = await anext(line async for line in lines if line.startswith("data: "))
            frame = json.loads(data[6:])
            require(
                frame["order_id"] == first
                and frame["status"] == "READY"
                and frame["rider"]["id"] == rider["id"]
                and frame["eta_seconds"] > 0,
                "Invalid tracking snapshot",
            )
    for status in ("PICKED_UP", "DELIVERED"):
        for uid in route:
            await stage(uid, rider, status)
    for uid in route:
        require((await read(uid))["status"] == "DELIVERED", "Incomplete delivery")
    print(f"Passed {scenario} delivery check")
    if scenario == "batch":
        replies = await asyncio.gather(
            *(
                client.post(
                    "/api/support/ask", headers=headers(customer), json={"question": "hello"}
                )
                for _ in range(11)
            )
        )
        require(sorted(r.status_code for r in replies) == [200] * 10 + [429], "Rate limit failed")
        print("Passed support rate limit check")


async def simulate(client, args, secret):
    admin = os.getenv("ADMIN_TOKEN")
    if not admin and os.getenv("ADMIN_EMAIL") and os.getenv("ADMIN_PASSWORD"):
        login = await client.post(
            "/api/auth/login",
            json={"email": os.environ["ADMIN_EMAIL"], "password": os.environ["ADMIN_PASSWORD"]},
        )
        admin = login.raise_for_status().json()["access_token"]
    require(admin, "Supply ADMIN_TOKEN or admin login credentials for the final audit")
    actors = await seed(client, ORIGIN, args.riders, 10, 20)
    counts = Counter()
    orders = {}
    owners = {}
    positions = {actor["id"]: asyncio.Lock() for actor in actors["riders"]}
    reactions = {}
    assigned = set()
    seen = set()
    done = asyncio.Event()

    async def post(path, actor, data):
        response = await client.post(path, headers=headers(actor), json=data)
        return response.raise_for_status().json()

    async def move(actor, point, uid=None):
        # A heartbeat or a second delivery must not move this rider during the handoff.
        async with positions[actor["id"]]:
            await post(f"/api/riders/{actor['id']}/location", actor, point)
            if uid:
                return await handover(client, uid, owners[uid])

    async def stage(uid, actor, status):
        payload = {"status": status}
        if status == "DELIVERED":
            payload["otp"] = await move(actor, orders[uid]["drop"], uid)
        # A shared rider must finish the preceding stop on the other task.
        async with asyncio.timeout(25):
            while True:
                result = await client.post(
                    f"/api/orders/{uid}/status", headers=headers(actor), json=payload
                )
                if (
                    result.status_code != 409
                    or result.json()["error"]["code"] != "ROUTE_OUT_OF_ORDER"
                ):
                    return result.raise_for_status().json()
                await asyncio.sleep(0.2)

    async def watch(uid, customer):
        first = True
        previous = None
        async with client.stream(
            "GET", f"/api/orders/{uid}/track", headers=headers(customer), timeout=25
        ) as stream:
            stream.raise_for_status()
            async for line in stream.aiter_lines():
                if line.startswith("data: "):
                    frame = json.loads(line[6:])
                    if frame.get("rider") and not frame["stale"] and not frame.get("batched"):
                        point = frame["rider"]
                        target = frame["drop" if frame["status"] == "PICKED_UP" else "pickup"]
                        metres = math.hypot(
                            (point["lat"] - target["lat"]) * 111000,
                            (point["lng"] - target["lng"]) * 97000,
                        )
                        if (
                            previous
                            and previous[0] == frame["version"]
                            and metres < previous[1] - 10
                        ):
                            counts["eta_approaches"] += 1
                            require(
                                frame["eta_seconds"] <= previous[2] + 1, "ETA rose during approach"
                            )
                        previous = (frame["version"], metres, frame["eta_seconds"])
                    continue
                if line.startswith("event: "):
                    name = line[7:]
                    require(not first or name == "snapshot", "Snapshot missing")
                    first = False
                    counts["sse_events"] += 1
                    if name == "end":
                        counts["streams_ended"] += 1
                        return

    async def checkout(i):
        rng = random.Random(args.seed + i)  # noqa: S311
        customer = actors["customers"][i % 20]
        shop = actors["restaurants"][i % 10]
        drop = {"lat": ORIGIN["lat"] + rng.uniform(-0.01, 0.01), "lng": 77.21}
        result = await paid_order(client, secret, customer, shop, drop, counts, i)
        uid = result["id"]
        require(uid not in orders, "Duplicate order ID")
        orders[uid] = result
        owners[uid] = customer
        # Reordering rider polls must not change which orders exercise expiry.
        reactions[uid] = rng
        await stage(uid, shop, "ACCEPTED")
        if i < min(20, args.orders):
            group.create_task(watch(uid, customer))
        await asyncio.sleep(rng.uniform(0.1, 1))
        await stage(uid, shop, "READY")
        counts["ready"] += 1

    async def deliver(actor, offer, delay):
        uid = offer["order_id"]
        await asyncio.sleep(delay)
        url = f"/api/riders/{actor['id']}/offers/{offer['offer_id']}/accept"
        result = await client.post(url, headers=headers(actor))
        if result.status_code == 409:
            code = result.json()["error"]["code"]
            if code == "OFFER_EXPIRED":
                counts["late_rejected" if delay > 30 else "expired_before_accept"] += 1
                return
            if delay <= 30 and code == "ORDER_UNAVAILABLE":
                counts["route_changes"] += 1
                return
        require(delay <= 30, "Late offer was not rejected as expired")
        result.raise_for_status()
        require(uid not in assigned, "Double assignment")
        assigned.add(uid)
        await move(actor, ORIGIN)
        await stage(uid, actor, "PICKED_UP")
        await asyncio.sleep(0.6)
        await move(actor, orders[uid]["drop"])
        await asyncio.sleep(0.4)
        final = await stage(uid, actor, "DELIVERED")
        require(final["rider_id"] == actor["id"], "Wrong delivery rider")
        orders[uid] = final
        counts["delivered"] += 1
        if counts["delivered"] == args.orders:
            done.set()

    async def ride(i, actor):
        # Spread the first pings and polls across one second.
        await asyncio.sleep(i / args.riders)
        rng = random.Random(args.seed + 10000 + i)  # noqa: S311
        path = f"/api/riders/{actor['id']}"
        lat, lng = ORIGIN["lat"] + rng.uniform(-0.01, 0.01), 77.2 + rng.uniform(-0.01, 0.01)
        next_ping = 0
        while not done.is_set():
            if time.monotonic() >= next_ping:
                lat += rng.uniform(-0.0004, 0.0004)
                lng += rng.uniform(-0.0004, 0.0004)
                await move(actor, {"lat": lat, "lng": lng})
                next_ping = time.monotonic() + 5
            result = (
                (await client.get(path + "/offers", headers=headers(actor)))
                .raise_for_status()
                .json()
            )
            for item in result["offers"]:
                require(set(item) == {"order_id", "offer_id"}, "Unexpected offer fields")
                if item["order_id"] not in orders or item["offer_id"] in seen:
                    continue
                seen.add(item["offer_id"])
                delay = offer_delay(reactions[item["order_id"]], args.fast)
                if delay is None:
                    counts["ignored"] += 1
                    continue
                group.create_task(deliver(actor, item, delay))
            await asyncio.sleep(1)

    async with asyncio.timeout(args.duration + 90), asyncio.TaskGroup() as group:
        for i, actor in enumerate(actors["riders"]):
            group.create_task(ride(i, actor))
        start = time.monotonic() + 1
        for i in range(args.orders):
            await asyncio.sleep(max(0, start + i * args.duration / args.orders - time.monotonic()))
            group.create_task(checkout(i))
        await done.wait()
    ids = list(orders)
    rows = []
    for start in range(0, len(ids), 25):
        result = (
            (
                await client.get(
                    "/api/admin/invariants",
                    headers=headers({"token": admin}),
                    params={"order_id": ids[start : start + 25]},
                )
            )
            .raise_for_status()
            .json()
        )
        require(result["violations"] == 0, "Assignment audit failed")
        rows.extend(result["attempts"])
    created = [datetime.fromisoformat(o["created_at"]) for o in orders.values()]
    report = {
        "created": len(ids),
        "arrival_span_s": round((max(created) - min(created)).total_seconds(), 3),
        "assigned": len(assigned),
        "riders": args.riders,
        **counts,
        **timing(rows),
        **progress(orders.values(), rows),
        "violations": result["violations"],
    }
    print(json.dumps(report, indent=2))
    require(
        report["offered"] == report["accepted"] == counts["delivered"] == args.orders,
        "Incomplete delivery",
    )
    require(counts["streams_ended"] == min(args.orders, 20), "Tracking ended early")


async def main():
    load_dotenv(".env")
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--orders", type=int, default=200)
    parser.add_argument("--riders", type=int, default=100)
    parser.add_argument("--duration", type=int, default=120)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--lat", type=float, default=28.61)
    parser.add_argument(
        "--check-release", action="store_true", help="Verify one paid delivery and exit"
    )
    parser.add_argument(
        "--check-bonuses",
        action="store_true",
        help="Require batch and surge deliveries before load",
    )
    parser.add_argument(
        "--fast", action="store_true", help="Skip intentional expiry and accept promptly"
    )
    parser.add_argument(
        "--require-live-ai", action="store_true", help="Fail if either support intent falls back"
    )
    args = parser.parse_args()
    if args.require_live_ai and not args.check_release:
        parser.error("--require-live-ai needs --check-release")
    ORIGIN["lat"] = args.lat
    url = httpx.URL(args.base_url)
    if url.scheme != "https" and url.host not in ("127.0.0.1", "localhost", "::1"):
        parser.error("Use HTTPS outside loopback")
    if args.orders < 1 or not 1 <= args.riders <= 500 or args.duration < 1:
        parser.error("Use positive counts and at most 500 riders")
    async with httpx.AsyncClient(
        base_url=url,
        timeout=15,
        limits=httpx.Limits(max_connections=args.riders + 80, max_keepalive_connections=35),
    ) as client:
        secret = os.environ["WEBHOOK_SECRET"].encode()
        if args.check_release:
            await check_delivery(client, secret, "release", args.require_live_ai)
        if args.check_bonuses:
            for scenario in ("batch", "surge"):
                await check_delivery(client, secret, scenario)
        if not args.check_release:
            await simulate(client, args, secret)


if __name__ == "__main__":
    asyncio.run(main())
