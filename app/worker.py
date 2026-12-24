# ADDED: Worker jobs finish the current transaction before shutdown.
import asyncio
import signal

from app.core.clock import Clock
from app.core.config import Settings
from app.core.db import Database
from app.core.logging import logger
from app.modules.orders.service import cleanup


async def run_worker(stop: asyncio.Event) -> None:
    settings = Settings()
    db = Database(settings)
    clock = Clock()
    try:
        while not stop.is_set():
            try:
                await cleanup(db, clock.now(), settings)
            except Exception as exc:
                logger.error("cleanup_failed", error=type(exc).__name__)
            try:
                await asyncio.wait_for(stop.wait(), 60)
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
