# ADDED: Drive the public API with independent moving riders and paid orders.
import argparse
import asyncio
import hmac
import json
import math
import os
import random
import time
from collections import Counter
from datetime import datetime
from uuid import uuid4

import httpx
from dotenv import load_dotenv

ORIGIN = {"lat": 28.61, "lng": 77.2}


def headers(actor):
    return {"Authorization": "Bearer " + actor["token"]}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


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


async def simulate(client, args):
    secret = os.environ["WEBHOOK_SECRET"].encode()
    admin = os.getenv("ADMIN_TOKEN")
    if not admin and os.getenv("ADMIN_EMAIL") and os.getenv("ADMIN_PASSWORD"):
        login = await client.post(
            "/api/auth/login",
            json={"email": os.environ["ADMIN_EMAIL"], "password": os.environ["ADMIN_PASSWORD"]},
        )
        admin = login.raise_for_status().json()["access_token"]
    require(admin, "Supply ADMIN_TOKEN or admin login credentials for the final audit")
    actors = (
        (
            await client.post(
                "/api/eval/actors",
                json={
                    "riders": args.riders,
                    "restaurants": 10,
                    "customers": 20,
                    "rider_capacity": 2,
                    "near": ORIGIN,
                },
            )
        )
        .raise_for_status()
        .json()
    )
    require(len(actors["riders"]) == args.riders, "Incorrect rider count")
    counts = Counter()
    orders = {}
    assigned = set()
    seen = set()
    done = asyncio.Event()

    async def post(path, actor, data):
        response = await client.post(path, headers=headers(actor), json=data)
        return response.raise_for_status().json()

    async def stage(uid, actor, status):
        # FIXED: A shared rider must finish the preceding stop on the other task.
        async with asyncio.timeout(25):
            while True:
                result = await client.post(
                    f"/api/orders/{uid}/status", headers=headers(actor), json={"status": status}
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
        fields = {
            "restaurant_id": shop["id"],
            "items": [{"name": "Roll", "price": 18000, "quantity": 1}],
            "drop": {"lat": ORIGIN["lat"] + rng.uniform(-0.01, 0.01), "lng": 77.21},
        }
        head = headers(customer) | {"Idempotency-Key": str(uuid4())}
        result = (
            (await client.post("/api/orders", json=fields, headers=head)).raise_for_status().json()
        )
        uid = result["id"]
        require(uid not in orders, "Duplicate order ID")
        orders[uid] = result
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
        require(await pay(body) == 200, "Payment failed")
        counts["paid"] += 1
        if i % 20 == 0:
            require(await pay(body) == 409, "Payment replay accepted")
            counts["webhook_replays"] += 1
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
        if delay > 30:
            require(result.status_code == 409, "Late offer accepted")
            counts["late_rejected"] += 1
            return
        if result.status_code == 409 and result.json()["error"]["code"] == "ORDER_UNAVAILABLE":
            counts["route_changes"] += 1
            return
        result.raise_for_status()
        require(uid not in assigned, "Double assignment")
        assigned.add(uid)
        await post(f"/api/riders/{actor['id']}/location", actor, ORIGIN)
        await stage(uid, actor, "PICKED_UP")
        await asyncio.sleep(0.6)
        await post(f"/api/riders/{actor['id']}/location", actor, orders[uid]["drop"])
        await asyncio.sleep(0.4)
        final = await stage(uid, actor, "DELIVERED")
        require(final["rider_id"] == actor["id"], "Wrong delivery rider")
        counts["delivered"] += 1
        if counts["delivered"] == args.orders:
            done.set()

    async def ride(i, actor):
        rng = random.Random(args.seed + 10000 + i)  # noqa: S311
        path = f"/api/riders/{actor['id']}"
        lat, lng = ORIGIN["lat"] + rng.uniform(-0.01, 0.01), 77.2 + rng.uniform(-0.01, 0.01)
        next_ping = 0
        while not done.is_set():
            if time.monotonic() >= next_ping:
                lat += rng.uniform(-0.0004, 0.0004)
                lng += rng.uniform(-0.0004, 0.0004)
                await post(path + "/location", actor, {"lat": lat, "lng": lng})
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
                draw = rng.random()
                if not args.fast and draw < 0.10:
                    continue
                delay = 0.2 if args.fast else 31 if draw < 0.15 else rng.uniform(0, 20)
                group.create_task(deliver(actor, item, delay))
            await asyncio.sleep(1)

    async with asyncio.timeout(args.duration + 90), asyncio.TaskGroup() as group:
        for i, actor in enumerate(actors["riders"]):
            group.create_task(ride(i, actor))
        start = time.monotonic()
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
    report = {
        "created": len(ids),
        "assigned": len(assigned),
        "riders": args.riders,
        **counts,
        **timing(rows),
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
        "--fast", action="store_true", help="Skip intentional expiry and accept promptly"
    )
    args = parser.parse_args()
    ORIGIN["lat"] = args.lat
    url = httpx.URL(args.base_url)
    if url.scheme != "https" and url.host not in ("127.0.0.1", "localhost", "::1"):
        parser.error("Use HTTPS outside loopback")
    if args.orders < 1 or not 1 <= args.riders <= 500 or args.duration < 1:
        parser.error("Use positive counts and at most 500 riders")
    async with httpx.AsyncClient(
        base_url=url,
        timeout=15,
        limits=httpx.Limits(max_connections=75, max_keepalive_connections=35),
    ) as client:
        await simulate(client, args)


if __name__ == "__main__":
    asyncio.run(main())
