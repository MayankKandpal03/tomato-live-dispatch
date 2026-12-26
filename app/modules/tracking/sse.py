# ADDED: Check ownership before sending stream headers. Reconnect with a fresh snapshot.
import json
from collections.abc import AsyncIterator
from contextlib import aclosing
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from app.core.metrics import connections
from app.modules.auth.deps import CurrentUser
from app.modules.tracking.service import authorize, frames

router = APIRouter(tags=["Tracking"])


@router.get(
    "/api/orders/{id}/track",
    summary="Stream customer tracking updates",
    response_class=StreamingResponse,
    responses={
        200: {
            "content": {
                "text/event-stream": {
                    "example": (
                        "event: snapshot\nid: 1\n"
                        'data: {"order_id":"ea257914-d064-45b3-986f-18bd7d9ba437",'
                        '"status":"READY","version":4,"pickup":{"lat":28.61,"lng":77.20},'
                        '"drop":{"lat":28.62,"lng":77.21},"rider":null,"stale":false,'
                        '"offline":false,"batched":false,"stops_before_you":0,'
                        '"eta_seconds":615,"eta_at":"2026-12-26T13:10:15+00:00"}\n\n'
                    )
                }
            }
        }
    },
)
async def track(
    id: UUID,
    request: Request,
    actor: CurrentUser,
) -> StreamingResponse:
    """
    The owning customer or an admin sends the bearer token in the Authorization header. Use
    streaming `fetch` or `curl -N`. A URL token alone returns 401.

    Read `snapshot` first, then `status` and `location`. Location frames can also update the
    ETA. Ignore keepalive comments. Hide stale rider positions. Close on `end` and authenticate
    again on `TOKEN_EXPIRED`. Reconnecting starts a new snapshot.
    """
    state = request.app.state
    order = await authorize(state, id, actor)

    async def stream() -> AsyncIterator[str]:
        sequence = 0
        with connections.labels("sse").track_inprogress():
            async with aclosing(frames(state, order, actor)) as events:
                async for name, data in events:
                    if name == "heartbeat":
                        yield ": keepalive\n\n"
                        continue
                    sequence += 1
                    yield f"event: {name}\nid: {sequence}\ndata: {json.dumps(data)}\n\n"

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
