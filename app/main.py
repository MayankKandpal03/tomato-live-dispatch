from fastapi import FastAPI

from app.core.clock import Clock
from app.core.config import Settings
from app.core.middleware import install_http


# ADDED: Keep mutable application state scoped to each app instance.
def create_app(settings: Settings, clock: Clock) -> FastAPI:
    app = FastAPI(title="Tomato Live")
    app.state.settings = settings
    app.state.clock = clock
    # UPDATED: Apply the same HTTP contract to every app instance.
    install_http(app, settings)
    return app


asgi = create_app(Settings(), Clock())
