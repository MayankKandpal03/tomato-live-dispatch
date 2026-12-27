# ADDED: Read the batch once and skip messages for stale or missing orders.
import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

from app.modules.dispatch import queue, routing
from app.modules.orders.models import Order, PaymentStatus, Status


async def test_window_reads_once_and_checks_zones_concurrently(settings, clock, monkeypatch):
    settings.surge_enabled = True
    ids = [uuid4() for _ in range(6)]
    rows = {
        uid: Order(
            id=uid,
            status=Status.READY,
            payment_status=PaymentStatus.PAID,
            dispatch_attempts=int(uid == ids[-2]),
        )
        for uid in ids[:-1]
    }
    messages = [(b"id", {b"order_id": str(uid).encode(), b"round_no": b"0"}) for uid in ids]
    db = AsyncMock()
    db.transaction.return_value = rows
    started = set()
    all_started = asyncio.Event()

    async def zone(db, redis, order, now, settings):
        started.add(order.id)
        if len(started) == 4:
            all_started.set()
        await all_started.wait()
        return "normal"

    monkeypatch.setattr(routing, "zone", zone)
    async with asyncio.timeout(2):
        ready, proposals = await queue.window(db, AsyncMock(), clock, settings, messages)
    db.transaction.assert_awaited_once()
    assert set(ready) == started == set(ids[:-2])
    assert proposals == dict.fromkeys(started, (None, "normal"))


async def test_failed_batch_read_retries_individual_messages(settings, clock, monkeypatch):
    db, redis, dispatch = AsyncMock(), AsyncMock(), AsyncMock()
    db.transaction.side_effect = TimeoutError
    uid = uuid4()
    redis.xautoclaim.return_value = (
        b"0",
        [(b"1-0", {b"order_id": str(uid).encode(), b"round_no": b"0"})],
    )
    monkeypatch.setattr(queue, "dispatch", dispatch)
    assert await queue.consume(db, redis, clock, settings)
    dispatch.assert_awaited_once_with(db, redis, clock, settings, uid, 0, None, None)
    redis.xack.assert_awaited_once_with(queue.STREAM, queue.GROUP, b"1-0")
