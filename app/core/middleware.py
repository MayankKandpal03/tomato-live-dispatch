from functools import partial
from typing import Annotated
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, StringConstraints, model_validator
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.requests import ClientDisconnect
from starlette.types import Message, Receive, Scope, Send
from structlog.contextvars import bound_contextvars

from app.core.config import Settings
from app.core.errors import error_response, register_error_handlers
from app.core.logging import configure_logging, logger

MAX_BODY_BYTES = 256 * 1024
# FIXED: PostgreSQL text and JSONB cannot store a NUL character.
StoredText = Annotated[str, StringConstraints(pattern=r"^[^\x00]*$")]


# ADDED: Only inspect decoded models, never parse raw webhook bytes for logging.
class RequestBody(BaseModel):
    @model_validator(mode="before")
    @classmethod
    def log_extra_fields(cls, data: object) -> object:
        if isinstance(data, dict):
            count = len(data.keys() - cls.model_fields.keys())
            if count:
                logger.debug("ignored_fields", count=count)
        return data


async def limited_body(request: Request) -> bytes:
    length = request.headers.get("content-length", "0")
    if not length.isdecimal():
        raise HTTPException(400)
    try:
        size = int(length)
    except ValueError:
        raise HTTPException(413) from None
    if size > MAX_BODY_BYTES:
        raise HTTPException(413)

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY_BYTES:
            raise HTTPException(413)
        body.extend(chunk)
    return bytes(body)


class HTTPMiddleware(CORSMiddleware):
    def preflight_response(self, request_headers: Headers) -> Response:
        response = super().preflight_response(request_headers)
        if response.status_code == 400:
            raise HTTPException(400, headers={"Vary": response.headers["Vary"]})
        return response

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await super().__call__(scope, receive, send)
            return

        request = Request(scope, receive)
        request_id = request.state.request_id = uuid4().hex
        started = False
        body: bytes | None

        async def send_response(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                remaining = getattr(request.state, "remaining", None)
                if remaining is not None:
                    MutableHeaders(scope=message)["X-RateLimit-Remaining"] = str(remaining)
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
                route = getattr(scope.get("route"), "path", "unmatched")
                logger.info("http_request", route=route, status=message["status"])
            await send(message)

        # Replay only the bounded bytes. SSE must still receive disconnects.
        async def replay() -> Message:
            nonlocal body
            if body is None:
                return await receive()
            content, body = body, None
            return {"type": "http.request", "body": content}

        with bound_contextvars(request_id=request_id):
            try:
                body = await limited_body(request)
                await super().__call__(scope, replay, send_response)
            except ClientDisconnect:
                return
            except Exception as exc:
                # Starlette re-raises unexpected failures into raw server logs.
                if started:
                    raise RuntimeError("Response stream failed") from None
                response = error_response(request_id, exc)
                send_error = partial(self.send, send=send_response, request_headers=request.headers)
                await response(scope, receive, send_error)


def install_http(app: FastAPI, settings: Settings) -> None:
    configure_logging(settings.log_level)
    register_error_handlers(app)
    app.add_middleware(
        HTTPMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Request-ID"],
        expose_headers=["Retry-After", "X-Request-ID", "X-RateLimit-Remaining"],
    )
