from fastapi import FastAPI

from app.core.clock import Clock
from app.core.config import Settings


# ADDED: Keep mutable application state scoped to each app instance.
def create_app(settings: Settings, clock: Clock) -> FastAPI:
    app = FastAPI(title="Tomato Live")
    app.state.settings = settings
    app.state.clock = clock
    return app


asgi = create_app(Settings(), Clock())
