# ADDED: Exercise the real HTTP boundary without exposing test routes in production.
import json
import logging
import traceback
from collections.abc import AsyncIterator, Callable
from uuid import UUID

import pytest
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from httpx import ASGITransport, AsyncClient
from httpx import Response as HTTPResponse

from app.core.errors import AppError
from app.core.middleware import RequestBody


class Item(RequestBody):
    amount: int


@pytest.fixture(autouse=True)
def routes(app: FastAPI) -> None:
    @app.post("/echo")
    async def echo(request: Request) -> Response:
        return Response(await request.body())

    @app.post("/validate")
    async def validate(item: Item) -> Item:
        return item

    @app.get("/domain")
    async def domain() -> None:
        raise AppError("OFFER_EXPIRED", 409, "Offer expired", {"offer_id": "demo"})

    @app.get("/fail")
    async def fail() -> None:
        raise RuntimeError("private")

    @app.get("/unavailable")
    async def unavailable() -> None:
        raise HTTPException(503, detail="private")


async def chunks(size: int) -> AsyncIterator[bytes]:
    while size:
        chunk = b"x" * min(size, 65536)
        yield chunk
        size -= len(chunk)


@pytest.fixture
def logs(caplog: pytest.LogCaptureFixture) -> Callable[[], str]:
    caplog.set_level(logging.DEBUG)
    return lambda: caplog.text


def assert_error(response: HTTPResponse, status: int, code: str) -> None:
    assert response.status_code == status
    error = response.json()["error"]
    assert error["code"] == code
    assert error["message"]
    assert isinstance(error["details"], dict)
    assert error["request_id"] == response.headers["x-request-id"]
    assert UUID(error["request_id"]).version == 4
    assert "private" not in response.text


async def test_limits_and_failure(api: AsyncClient, logs: Callable[[], str]) -> None:
    r = await api.post("/echo", content=chunks(262145))
    assert "content-length" not in r.request.headers
    assert_error(r, 413, "PAYLOAD_TOO_LARGE")

    r = await api.get("/fail?token=hideMe", headers={"Authorization": "Bearer hideMe"})
    assert_error(r, 500, "INTERNAL")
    assert r.headers["x-request-id"] in logs()
    assert "hideMe" not in logs() and "private" not in logs()


async def test_exact_limit_and_bytes(api: AsyncClient) -> None:
    r = await api.post("/echo", content=chunks(262144))
    assert r.status_code == 200 and r.content == b"x" * 262144
    raw = b' { "amount" : 200, "note": "\\u0041" }\n'
    r = await api.post("/echo", content=raw, headers={"Content-Type": "application/json"})
    assert r.content == raw


async def test_oversize_stops_reading(api: AsyncClient) -> None:
    async def too_large() -> AsyncIterator[bytes]:
        yield b"x" * 262145
        pytest.fail("read beyond the limit")

    r = await api.post("/echo", content=too_large())
    assert_error(r, 413, "PAYLOAD_TOO_LARGE")
    r = await api.post("/echo", content=b"x" * 262145)
    assert_error(r, 413, "PAYLOAD_TOO_LARGE")


async def test_http_errors(api: AsyncClient) -> None:
    assert_error(await api.get("/missing"), 404, "NOT_FOUND")
    r = await api.get("/echo")
    assert_error(r, 405, "METHOD_NOT_ALLOWED")
    assert r.headers["allow"] == "POST"
    r = await api.get("/unavailable")
    assert_error(r, 503, "SERVICE_UNAVAILABLE")
    assert int(r.headers["retry-after"]) > 0


# ADDED: The fallback must respect HTTP header casing.
@pytest.mark.parametrize("status", [429, 503])
async def test_custom_retry_after(app: FastAPI, api: AsyncClient, status: int) -> None:
    @app.get("/retry")
    async def retry() -> None:
        raise HTTPException(status, headers={"retry-after": "30"})

    r = await api.get("/retry")
    assert r.status_code == status
    assert r.headers.get_list("retry-after") == ["30"]


async def test_spoofed_id_and_cors(api: AsyncClient) -> None:
    origin = "https://example.test"
    headers = {"Origin": origin, "X-Request-ID": "spoofed"}
    r = await api.post("/echo", headers=headers, content=b"hello")
    assert r.headers["access-control-allow-origin"] == origin
    assert UUID(r.headers["x-request-id"]).version == 4
    headers["Origin"] = "https://other.test"
    r = await api.get("/missing", headers=headers)
    assert "access-control-allow-origin" not in r.headers
    assert_error(r, 404, "NOT_FOUND")

    headers["Access-Control-Request-Method"] = "POST"
    r = await api.options("/echo", headers=headers)
    assert "access-control-allow-origin" not in r.headers
    assert_error(r, 400, "BAD_REQUEST")
    headers["Origin"] = origin
    r = await api.options("/echo", headers=headers)
    assert r.headers["access-control-allow-origin"] == origin
    assert UUID(r.headers["x-request-id"]).version == 4


@pytest.mark.parametrize(
    ("content_type", "body"),
    [
        ("text/plain", b'{"amount":1}'),
        ("application/json", b'{"amount":"private"'),
        ("application/json", b'{"amount":"private"}'),
        ("application/json", b"\xff"),
    ],
)
async def test_bad_input(api: AsyncClient, content_type: str, body: bytes) -> None:
    r = await api.post("/validate", content=body, headers={"content-type": content_type})
    assert_error(r, 422, "VALIDATION_ERROR")


async def test_extra_fields(api: AsyncClient, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="app")
    r = await api.post("/validate", json={"amount": 1, "private": "hideMe"})
    assert r.json() == {"amount": 1}
    assert "ignored_fields" in caplog.text
    assert "private" not in caplog.text and "hideMe" not in caplog.text


async def test_domain_error(api: AsyncClient) -> None:
    r = await api.get("/domain")
    assert_error(r, 409, "OFFER_EXPIRED")
    assert r.json()["error"]["details"] == {"offer_id": "demo"}
    assert r.json()["error"]["message"] == "Offer expired"


async def test_chunked_failure_and_access_log(
    api: AsyncClient, logs: Callable[[], str], caplog: pytest.LogCaptureFixture
) -> None:
    r = await api.request(
        "GET", "/fail?token=hideMe", content=chunks(100), headers={"Origin": "https://example.test"}
    )
    assert_error(r, 500, "INTERNAL")
    assert r.headers["access-control-allow-origin"] == "https://example.test"
    events = [json.loads(record.message) for record in caplog.records if record.name == "app"]
    assert any(
        event["event"] == "request_failed" and event["request_id"] == r.headers["x-request-id"]
        for event in events
    )
    logging.getLogger("uvicorn.access").info("GET /fail?token=hideMe")
    assert "hideMe" not in logs() and "private" not in logs()


async def test_invalid_length(api: AsyncClient) -> None:
    r = await api.post("/echo", content=b"ok", headers={"Content-Length": "bad"})
    assert_error(r, 400, "BAD_REQUEST")


async def test_body_limit_before_preflight(api: AsyncClient) -> None:
    r = await api.request(
        "OPTIONS",
        "/echo",
        content=chunks(262145),
        headers={"Origin": "https://example.test", "Access-Control-Request-Method": "POST"},
    )
    assert_error(r, 413, "PAYLOAD_TOO_LARGE")


async def test_stream_failure_after_headers(app: FastAPI, api: AsyncClient) -> None:
    async def frames() -> AsyncIterator[bytes]:
        yield b"data: first\n\n"
        raise RuntimeError("private")

    @app.get("/stream")
    async def stream() -> StreamingResponse:
        return StreamingResponse(frames(), media_type="text/event-stream")

    r = await api.get("/stream")
    assert r.status_code == 200
    assert r.content == b"data: first\n\n"
    assert UUID(r.headers["x-request-id"]).version == 4

    # ADDED: Check the exception and traceback seen by the server.
    transport = ASGITransport(app=app, raise_app_exceptions=True)
    async with AsyncClient(transport=transport, base_url=api.base_url) as client:
        with pytest.raises(RuntimeError, match="^Response stream failed$") as exc:
            await client.get("/stream")
    assert "private" not in "".join(traceback.format_exception(exc.value))
