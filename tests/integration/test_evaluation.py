# ADDED: Give this cohort a private marker so the test cannot reset another test.
from uuid import UUID, uuid4

from sqlalchemy import update

from app.modules.auth.models import User
from app.modules.dispatch import queue
from app.modules.orders.models import Order
from app.modules.riders.location_store import GEO
from scripts import evaluation


async def test_reset_only_marked_data(state, ready_order, cohort, ping, monkeypatch):
    marker = uuid4()
    monkeypatch.setattr(evaluation, "EVALUATION", marker)
    monkeypatch.setattr(queue, "STREAM", f"test:{marker}")
    first, other = cohort["riders"][:2]
    await ping(first)
    await ping(other)
    order = UUID((await ready_order())["id"])
    actors = [UUID(first["id"]), UUID(cohort["customers"][0]["id"])]
    async with state.db.sessions.begin() as session:
        await session.execute(update(User).where(User.id.in_(actors)).values(sandbox_id=marker))
        await session.execute(update(Order).where(Order.id == order).values(sandbox_id=marker))
    await queue.enqueue(state.redis, uuid4(), 0)
    await state.redis.xgroup_create(queue.STREAM, queue.GROUP, id="0")
    await state.redis.xreadgroup(queue.GROUP, "test", {queue.STREAM: ">"}, count=2)
    counts = await evaluation.evaluation(state.db, state.redis, reset=False)
    assert counts == {"actors": 2, "orders": 1, "stream_entries": 1}
    assert await state.redis.xlen(queue.STREAM) == 2
    assert await evaluation.evaluation(state.db, state.redis, reset=True) == counts
    async with state.db.sessions() as session:
        assert await session.get(Order, order) is None
        assert await session.get(User, actors[1]) is None
        assert await session.get(User, UUID(other["id"]))
    assert await state.redis.zscore(GEO, first["id"]) is None
    assert await state.redis.zscore(GEO, other["id"]) is not None
    assert await state.redis.xlen(queue.STREAM) == 1
    assert len(await state.redis.xpending_range(queue.STREAM, queue.GROUP, "-", "+", 5)) == 1
    assert not any((await evaluation.evaluation(state.db, state.redis, reset=True)).values())
    await state.redis.delete(queue.STREAM)
