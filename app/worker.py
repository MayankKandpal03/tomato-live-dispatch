# UPDATED: Jobs run independently and finish the current transaction on shutdown.
import asyncio
import signal
from collections.abc import Awaitable, Callable

from redis.asyncio import Redis

from app.core.clock import Clock
from app.core.config import Settings
from app.core.db import Database
from app.core.logging import logger
from app.core.probes import HEARTBEAT
from app.core.redis import redis_client
from app.modules.dispatch import queue
from app.modules.orders import otp
from app.modules.orders.service import cleanup
from app.modules.payments.service import settle_refunds
from app.modules.riders.jobs import expire_riders, reoffer_offline
from app.modules.support.jobs import scan
from app.modules.tracking.hub import relay


async def periodic(stop: asyncio.Event, delay: float, job: Callable[[], Awaitable[object]]) -> None:
    while not stop.is_set():
        try:
            await job()
        except Exception as exc:
            logger.error("job_failed", error=type(exc).__name__)
            await asyncio.sleep(1)
        try:
            await asyncio.wait_for(stop.wait(), delay)
        except TimeoutError:
            continue


# UPDATED: Both entry points own their resources and start the same jobs.
async def run_worker(
    stop: asyncio.Event, db: Database, redis: Redis, clock: Clock, settings: Settings
) -> None:
    async with asyncio.TaskGroup() as jobs:

        async def consume() -> None:
            if await queue.consume(db, redis, clock, settings):
                await redis.set(HEARTBEAT, "ok", ex=12)

        jobs.create_task(periodic(stop, 0.01, consume))
        jobs.create_task(periodic(stop, 1, lambda: queue.expire(db, redis)))
        jobs.create_task(periodic(stop, 1, lambda: reoffer_offline(db, redis, clock, settings)))
        jobs.create_task(periodic(stop, 0.5, lambda: queue.wake(db, redis, clock, settings)))
        jobs.create_task(periodic(stop, 1, lambda: queue.reconcile(db, redis, clock)))
        jobs.create_task(periodic(stop, 0.3, lambda: relay(db, redis, clock)))
        jobs.create_task(periodic(stop, 60, lambda: scan(db, redis, settings, clock.now())))
        jobs.create_task(periodic(stop, 2, lambda: otp.scan(db, redis, clock.now())))
        jobs.create_task(periodic(stop, 5, lambda: cleanup(db, clock.now(), settings)))
        jobs.create_task(periodic(stop, 1, lambda: settle_refunds(db, clock.now())))
        jobs.create_task(
            periodic(
                stop, 1, lambda: expire_riders(db, redis, clock, settings.rider_offline_seconds)
            )
        )


async def main() -> None:
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    settings = Settings()
    db = Database(settings)
    try:
        async with redis_client(settings) as redis:
            await run_worker(stop, db, redis, Clock(), settings)
    finally:
        await db.engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
