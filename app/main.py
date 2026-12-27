import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Any

from fastapi import FastAPI

from app import worker
from app.core import metrics, probes
from app.core.clock import Clock
from app.core.config import Settings
from app.core.db import Database
from app.core.errors import ErrorResponse
from app.core.middleware import install_http
from app.core.redis import redis_client
from app.modules.admin import router as admin
from app.modules.auth import router as auth
from app.modules.eval import demo
from app.modules.eval import router as evaluation
from app.modules.memberships import router as memberships
from app.modules.orders import router as orders
from app.modules.payments import router as payments
from app.modules.restaurants import router as restaurants
from app.modules.reviews import router as reviews
from app.modules.riders import router as riders
from app.modules.support import router as support
from app.modules.support.llm_client import LLMClient
from app.modules.tracking import socketio_gateway, sse
from app.modules.tracking.hub import Hub


# ADDED: Always dispose the engine even if Redis setup or shutdown fails.
@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = app.state.settings
    db = Database(settings)
    try:
        async with redis_client(settings) as redis:
            app.state.db = db
            # ADDED: Identical checkouts share work only while the database write is in flight.
            app.state.checkouts = {}
            app.state.redis = redis
            app.state.hub = Hub(db, redis, app.state.notify)
            listener = asyncio.create_task(app.state.hub.listen())
            stop = asyncio.Event()
            embedded = None
            if settings.run_worker_in_api:
                embedded = asyncio.create_task(
                    worker.run_worker(stop, db, redis, app.state.clock, settings)
                )
            try:
                yield
            finally:
                stop.set()
                listener.cancel()
                with suppress(asyncio.CancelledError):
                    await listener
                if embedded:
                    await embedded
    finally:
        await db.engine.dispose()


options: dict[str, Any] = dict(
    title="Tomato Live",
    description=(
        "Follow an order from checkout to delivery. Register or log in, then paste the "
        "access token into **Authorize**. Switch tokens when changing roles.\n\n"
        "Use integer paise for money, metres for distance and seconds for ETA. "
        "Errors include `error.code`, `message`, `details` and `request_id`. "
        "Quote the `X-Request-ID` when reporting a failed request.\n\n"
        "[Reading guide and delivery walkthrough]"
        "(https://github.com/MayankKandpal03/tomato-live-dispatch#reading-guide)"
    ),
    lifespan=lifespan,
    responses={422: {"model": ErrorResponse}, "default": {"model": ErrorResponse}},
)


def configure(app: FastAPI, settings: Settings, clock: Clock) -> None:
    app.state.settings = settings
    app.state.clock = clock
    install_http(app, settings)
    app.include_router(probes.router)
    app.include_router(metrics.router)
    # ADDED: Hide the evaluation surface entirely outside the grader instance.
    app.include_router(admin.router)
    app.include_router(auth.router)
    app.include_router(payments.router)
    app.include_router(memberships.router)
    app.include_router(orders.router)
    app.include_router(restaurants.router)
    app.include_router(riders.router)
    app.include_router(reviews.router)
    app.include_router(sse.router)
    app.state.llm = LLMClient(settings)
    app.include_router(support.router)
    socketio_gateway.install(app)
    if settings.eval_enabled:
        app.include_router(evaluation.router)
    if settings.demo_enabled:
        app.include_router(demo.router)


def create_app(settings: Settings, clock: Clock) -> FastAPI:
    instance = FastAPI(**options)
    configure(instance, settings, clock)
    return instance


# Platform discovery expects a module-level FastAPI constructor.
app = FastAPI(**options)
configure(app, Settings(), Clock())
asgi = app
