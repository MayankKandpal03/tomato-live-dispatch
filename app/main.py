from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.core import metrics, probes
from app.core.clock import Clock
from app.core.config import Settings
from app.core.db import Database
from app.core.middleware import install_http
from app.core.redis import redis_client
from app.modules.admin import router as admin
from app.modules.auth import router as auth
from app.modules.eval import router as evaluation
from app.modules.memberships import router as memberships
from app.modules.orders import router as orders
from app.modules.payments import router as payments
from app.modules.restaurants import router as restaurants
from app.modules.riders import router as riders


# ADDED: Always dispose the engine even if Redis setup or shutdown fails.
@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = app.state.settings
    db = Database(settings)
    try:
        async with redis_client(settings) as redis:
            app.state.db = db
            app.state.redis = redis
            yield
    finally:
        await db.engine.dispose()


# UPDATED: Keep mutable application state scoped to each app instance.
def create_app(settings: Settings, clock: Clock) -> FastAPI:
    app = FastAPI(title="Tomato Live", lifespan=lifespan)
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
    if settings.eval_enabled:
        app.include_router(evaluation.router)
    return app


asgi = create_app(Settings(), Clock())
