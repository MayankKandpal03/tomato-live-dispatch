# ADDED: Concurrent duplicate HTTP requests should consume just one SQL connection.
import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

from starlette.datastructures import State

from app.modules.auth.models import Role
from app.modules.auth.schemas import Actor
from app.modules.orders.schemas import OrderInput
from app.modules.orders.service import create


async def test_checkout_shares_only_identical_pending_requests(settings, clock):
    gate = asyncio.Event()

    async def write(_):
        await gate.wait()
        return {"id": str(uuid4())}, False

    db = AsyncMock()
    db.transaction.side_effect = write
    state = State(dict(db=db, settings=settings, clock=clock, checkouts={}))
    actor = Actor(id=uuid4(), role=Role.CUSTOMER, expires_at=clock.now())
    data = OrderInput.model_validate(
        {"restaurant_id": uuid4(), "items": [{"name": "Roll", "price": 100, "quantity": 1}]}
    )
    burst = [asyncio.create_task(create(state, actor, data, "key")) for _ in range(20)]
    await asyncio.sleep(0)
    assert len(state.checkouts) == 1
    changed = data.model_copy(update={"note": "different"})
    other = asyncio.create_task(create(state, actor, changed, "key"))
    await asyncio.sleep(0)
    assert len(state.checkouts) == 2
    gate.set()
    results = await asyncio.gather(*burst)
    assert len({body["id"] for body, _ in results}) == 1
    assert sum(replay for _, replay in results) == 19
    assert (await other)[0] != results[0][0]
    assert db.transaction.await_count == 2
    assert not state.checkouts
