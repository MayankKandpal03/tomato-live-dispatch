# ADDED: Scan active promises in pages. Resolved reports leave the admin view.
from collections import Counter
from datetime import datetime
from functools import partial
from uuid import UUID

from redis.asyncio import Redis

from app.core.config import Settings
from app.core.db import Database
from app.modules.riders.location_store import SEEN
from app.modules.support import repository
from app.modules.support.delay_classifier import classify
from app.modules.support.models import DelayReport
from app.modules.support.schemas import Delay, Summary


async def scan(db: Database, redis: Redis, settings: Settings, now: datetime) -> None:
    cursor: UUID | None = None
    while page := await db.transaction(partial(repository.late_page, now=now, after=cursor)):
        ids = [order.id for order in page]
        partners = [order.batched_with for order in page if order.batched_with]
        outcomes = await db.transaction(partial(repository.outcomes, ids=ids))
        delivered = (
            await db.transaction(partial(repository.earlier_drops, ids=partners))
            if partners
            else set()
        )
        seen = await redis.zmscore(SEEN, [str(o.rider_id) for o in page])
        rows = []
        for order, score in zip(page, seen, strict=True):
            offline = not score or now.timestamp() - score >= settings.rider_offline_seconds
            evidence = classify(
                order,
                now,
                settings,
                *outcomes.get(order.id, (0, 0)),
                offline,
                order.batched_with in delivered,
            )
            rows.append(
                DelayReport(
                    order_id=order.id,
                    version=order.version,
                    reason=evidence[0],
                    evidence=evidence,
                    checked_at=now,
                )
            )
        await db.transaction(partial(repository.save, rows=rows))
        cursor = page[-1].id


async def report(db: Database, now: datetime) -> Summary:
    rows = await db.transaction(lambda s: repository.summary(s, now))
    recent = sorted(rows, key=lambda row: row.checked_at, reverse=True)[:20]
    return Summary(
        counts=dict(Counter(row.reason for row in rows)),
        examples=[Delay.model_validate(row, from_attributes=True) for row in recent],
    )
