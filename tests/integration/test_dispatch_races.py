# ADDED: Exercise real lock waits, interrupted reservations and concurrent state changes.
import asyncio
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from conftest import bearer
from sqlalchemy import func, insert, select, update

from app.modules.admin.repository import invariants
from app.modules.auth.models import Rider
from app.modules.dispatch import queue, repository, service
from app.modules.dispatch.matcher import dispatch
from app.modules.dispatch.models import Offer, OfferStatus
from app.modules.orders.models import Order, Status

pytestmark = pytest.mark.race


async def test_recovery_waits_for_unread_rounds(state, clock, ready_order, monkeypatch):
    monkeypatch.setattr(queue, "STREAM", "test:" + str(uuid4()))
    await state.redis.xgroup_create(queue.STREAM, queue.GROUP, id="0", mkstream=True)
    await ready_order()
    for _ in range(50):
        await queue.enqueue(state.redis, uuid4(), 0)
    before = await state.redis.xlen(queue.STREAM)
    clock.advance(10)
    await queue.reconcile(state.db, state.redis, clock)
    assert await state.redis.xlen(queue.STREAM) == before
    await state.redis.xreadgroup(queue.GROUP, "drain", {queue.STREAM: ">"}, count=before)
    await queue.reconcile(state.db, state.redis, clock)
    assert await state.redis.xlen(queue.STREAM) > before


async def test_lost_wakeup_and_interrupted_reservation(
    state, ready_order, ping, cohort, clock, monkeypatch
):
    monkeypatch.setattr(queue, "STREAM", "test:" + str(uuid4()))
    uid = UUID((await ready_order())["id"])
    # ADDED: Recovery must leave the just-enqueued round alone before its lease expires.
    await queue.reconcile(state.db, state.redis, clock)
    assert (
        sum(
            data[b"order_id"].decode() == str(uid)
            for _, data in await state.redis.xrange(queue.STREAM)
        )
        == 1
    )
    await state.redis.delete(queue.STREAM)
    clock.advance(5)
    while True:
        await queue.reconcile(state.db, state.redis, clock)
        rows = await state.redis.xrange(queue.STREAM)
        if any(data[b"order_id"].decode() == str(uid) for _, data in rows):
            break
        assert rows
        clock.advance(5)
        await state.redis.delete(queue.STREAM)
    await state.redis.delete(queue.STREAM)
    rider = cohort["riders"][0]
    await ping(rider)
    reserve = repository.reserve

    async def stop_after_reserve(session, rider_id, order):
        assert await reserve(session, rider_id, order)
        raise asyncio.CancelledError

    with monkeypatch.context() as change:
        change.setattr(repository, "reserve", stop_after_reserve)
        with pytest.raises(asyncio.CancelledError):
            await dispatch(state.db, state.redis, clock, state.settings, uid, 0)
    assert (await state.db.transaction(invariants))["violations"] == 0
    await dispatch(state.db, state.redis, clock, state.settings, uid, 0)
    assert await state.db.transaction(lambda s: repository.pending(s, uid))


async def test_expiry_during_accept_lock(client, state, cohort, ready_order, ping, assign):
    rider = cohort["riders"][0]
    await ping(rider)
    order = await ready_order()
    url = await assign(order, rider, accept=False)
    uid = UUID(order["id"])
    async with state.db.sessions.begin() as session:
        await session.execute(
            update(Offer)
            .where(Offer.order_id == uid)
            .values(expires_at=func.clock_timestamp() + timedelta(seconds=0.5))
        )
    async with state.db.sessions.begin() as session:
        await session.get(Order, uid, with_for_update=True)
        task = asyncio.create_task(client.post(url, headers=bearer(rider)))
        await asyncio.sleep(0.6)
        assert not task.done()
    result = await task
    assert result.status_code == 409 and result.json()["error"]["code"] == "OFFER_EXPIRED"
    assert (await state.db.transaction(invariants))["violations"] == 0


@pytest.fixture
async def fleet(client, state, ready_order):
    data = await client.post(
        "/api/eval/actors",
        json={
            "near": {"lat": 28.61, "lng": 77.2},
            "riders": 100,
            "restaurants": 0,
            "customers": 0,
            "rider_capacity": 2,
        },
    )
    riders = data.json()["riders"]
    # Copy the paid fixture for independent rows so this test times dispatch alone.
    first = UUID((await ready_order())["id"])
    async with state.db.sessions.begin() as session:
        order = await session.get(Order, first)
        values = {k: v for k, v in vars(order).items() if not k.startswith("_")}
        ids = [first] + [uuid4() for _ in range(299)]
        await session.execute(insert(Order), [dict(values, id=uid) for uid in ids[1:]])
    yield riders, ids
    async with state.redis.pipeline() as pipe:
        for rider in riders:
            uid = rider["id"]
            pipe.zrem("riders:geo", uid)
            pipe.zrem("riders:last_seen", uid)
            pipe.delete("rider:" + uid + ":loc")
        await pipe.execute()


async def test_300_ready_40_dispatchers(state, fleet, ping):
    riders, ids = fleet
    for i, rider in enumerate(riders):
        await ping(rider, 28.61 + i * 0.00001)

    async def worker(index):
        for uid in ids[index::40]:
            await dispatch(state.db, state.redis, state.clock, state.settings, uid, 0)

    await asyncio.gather(*(worker(i) for i in range(40)))
    async with state.db.sessions() as session:
        query = select(Offer).where(Offer.order_id.in_(ids), Offer.status == OfferStatus.PENDING)
        offers = (await session.scalars(query)).all()
        waiting = await session.scalar(
            select(func.count())
            .select_from(Order)
            .where(Order.id.in_(ids), Order.next_dispatch_at.is_not(None))
        )
    assert len(offers) == len({o.order_id for o in offers}) == 200
    assert len({o.rider_id for o in offers}) == 100
    assert waiting == 100
    assert (await state.db.transaction(invariants))["violations"] == 0


@pytest.mark.parametrize("expiry", [False, True], ids=["cancel-accept-pickup", "accept-expire"])
async def test_200_competing_transitions(client, cohort, state, fleet, expiry, ping):
    riders, ids = fleet
    for rider in riders:
        await ping(rider)
    ids = ids[:200]
    attempts = [uuid4() for _ in ids]
    async with state.db.sessions.begin() as session:
        now = await repository.wall_time(session)
        await session.execute(
            update(Rider)
            .where(Rider.id.in_([UUID(r["id"]) for r in riders]))
            .values(reserved_slots=2)
        )
        await session.execute(
            update(Order)
            .where(Order.id.in_(ids))
            .values(next_dispatch_at=None, dispatch_attempts=1)
        )
        await session.execute(
            insert(Offer),
            [
                dict(
                    id=attempts[i],
                    rider_id=UUID(riders[i % 100]["id"]),
                    order_id=uid,
                    status=OfferStatus.PENDING,
                    attempt=1,
                    distance_m=0,
                    created_at=now,
                    expires_at=now + timedelta(minutes=3),
                )
                for i, uid in enumerate(ids)
            ],
        )

    async def race(i):
        uid, oid = ids[i], attempts[i]
        rider = riders[i % 100]
        path = f"/api/riders/{rider['id']}/offers/{oid}/accept"

        async def accept():
            if expiry and i % 2:
                await asyncio.sleep(0.11)
            result = await client.post(path, headers=bearer(rider))
            assert result.status_code in (200, 409)

        async def stage(actor, status):
            result = await client.post(
                f"/api/orders/{uid}/status", headers=bearer(actor), json={"status": status}
            )
            # A rider racing their own acceptance may not own the order yet.
            if status == "PICKED_UP" and result.status_code == 403:
                assert result.json()["error"]["details"] == {}
                return
            assert result.status_code in (200, 409)

        if expiry:

            async def sweep():
                await asyncio.sleep(0.1)
                await service.respond(state.db, oid, OfferStatus.EXPIRED, order_id=uid)

            await asyncio.gather(accept(), sweep())
        else:
            calls = [
                accept(),
                stage(cohort["restaurants"][0], "CANCELLED"),
                stage(rider, "PICKED_UP"),
            ]
            await asyncio.gather(*(calls[i % 3 :] + calls[: i % 3]))

    for start in range(0, len(ids), 10):
        if expiry:
            async with state.db.sessions.begin() as session:
                await session.execute(
                    update(Offer)
                    .where(Offer.id.in_(attempts[start : start + 10]))
                    .values(expires_at=func.clock_timestamp() + timedelta(milliseconds=100))
                )
        await asyncio.gather(*(race(i) for i in range(start, start + 10)))
    async with state.db.sessions() as session:
        rows = (
            await session.execute(
                select(Order, Offer)
                .join(Offer, Offer.order_id == Order.id)
                .where(Order.id.in_(ids))
            )
        ).all()
    assert len(rows) == 200
    for order, offer in rows:
        if expiry:
            assert offer.status in (OfferStatus.ACCEPTED, OfferStatus.EXPIRED)
            assert order.status == Status.READY
        else:
            assert order.status in (Status.CANCELLED, Status.PICKED_UP)
            assert offer.status in (OfferStatus.ACCEPTED, OfferStatus.CANCELLED)
            if order.status == Status.PICKED_UP:
                assert offer.status == OfferStatus.ACCEPTED
        assert bool(order.rider_id) == (offer.status == OfferStatus.ACCEPTED)
    assert (await state.db.transaction(invariants))["violations"] == 0
