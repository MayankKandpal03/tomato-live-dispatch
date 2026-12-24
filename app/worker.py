# ADDED: Worker jobs finish the current transaction before shutdown.
import asyncio
import signal

from app.core.clock import Clock
from app.core.config import Settings
from app.core.db import Database
from app.core.logging import logger
from app.modules.orders.service import cleanup
from app.modules.payments.service import settle_refunds


async def run_worker(stop: asyncio.Event) -> None:
    settings = Settings()
    db = Database(settings)
    clock = Clock()
    next_cleanup = 0.0
    loop = asyncio.get_running_loop()
    try:
        while not stop.is_set():
            try:
                if loop.time() >= next_cleanup:
                    await cleanup(db, clock.now(), settings)
                    next_cleanup = loop.time() + 60
                await settle_refunds(db, clock.now())
            except Exception as exc:
                logger.error("job_failed", error=type(exc).__name__)
            try:
                await asyncio.wait_for(stop.wait(), 1)
            except TimeoutError:
                continue
    finally:
        await db.engine.dispose()


async def main() -> None:
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    await run_worker(stop)


if __name__ == "__main__":
    asyncio.run(main())
