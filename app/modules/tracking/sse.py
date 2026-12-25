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
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
)
async def track(
    id: UUID,
    request: Request,
    actor: CurrentUser,
) -> StreamingResponse:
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
