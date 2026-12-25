# ADDED: Repeat signed events through the real HTTP and PostgreSQL path.
import asyncio
from uuid import uuid4

import pytest
from conftest import bearer

from app.core.db import Database
from app.core.errors import AppError
from app.modules.payments.service import settle_refunds
from app.modules.payments.signature import verify


def test_bad_timestamp_and_signature():
    for header in ("", "t=²,v1=é", "t=1,t=1,v1=x", "t=" + "9" * 5000 + ",v1=x"):
        with pytest.raises(AppError) as exc:
            verify(b"{}", header, "demo", 1)
        assert exc.value.code == "INVALID_SIGNATURE"


async def test_replay_and_advance(place, pay, cohort, client):
    order = await place()
    event = str(uuid4())
    assert (await pay(order, valid=False)).status_code == 401
    assert (await pay(order, age=301)).status_code == 401
    assert (await pay(order, event_id="a\0b")).status_code == 422
    assert (await pay(order | {"id": str(uuid4())})).status_code == 404
    assert (await pay(order, event_id=event, amount=1)).status_code == 422
    results = await asyncio.gather(*(pay(order, event_id=event) for _ in range(20)))
    assert sorted(r.status_code for r in results) == [200] + [409] * 19
    path = "/api/orders/" + order["id"] + "/status"
    for stage in ("ACCEPTED", "READY"):
        r = await client.post(
            path, headers=bearer(cohort["restaurants"][0]), json={"status": stage}
        )
        assert r.status_code == 200, r.text
        assert r.json()["payment_status"] == "PAID" and r.json()["promised_at"]
    assert (
        await client.post(path, headers=bearer(cohort["restaurants"][0]), json={"status": "READY"})
    ).status_code == 409


async def test_refunds(client, clock, place, pay, cohort, service_settings):
    customer = bearer(cohort["customers"][0])

    async def cancel(order):
        result = await client.post(
            "/api/orders/" + order["id"] + "/status", json={"status": "CANCELLED"}, headers=customer
        )
        assert result.status_code == 200

    first, late, extra = await place(), await place(), await place()
    await pay(first)
    await cancel(first)
    await cancel(late)
    await pay(late, age=300)
    await pay(extra)
    await pay(extra)
    db = Database(service_settings)
    try:
        assert await settle_refunds(db, clock.now()) >= 3
        assert await settle_refunds(db, clock.now()) == 0
    finally:
        await db.engine.dispose()
    for order, expected in [(first, "REFUNDED"), (late, "REFUNDED"), (extra, "PAID")]:
        r = await client.get("/api/orders/" + order["id"], headers=customer)
        assert r.json()["payment_status"] == expected
