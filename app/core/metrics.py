# UPDATED: Count committed dispatch events received by this gateway.
from fastapi import APIRouter, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest
from redis.exceptions import RedisError

router = APIRouter(tags=["Operations"])
connections = Gauge("tracking_connections", "Active tracking streams", ["transport"])
support_answers = Counter("support_answers", "Order answers by tool selection", ["source"])
offers = Counter("dispatch_offers", "Committed offer events observed by the gateway", ["outcome"])
ready_time = Histogram("ready_to_offer_seconds", "Time from READY to each offer")
accept_time = Histogram(
    "offer_to_accept_seconds", "Time to accepted offer", buckets=(0.5, 1, 2, 5, 10, 15, 20, 25, 30)
)
pending = Gauge("dispatch_pending", "Unacknowledged dispatch messages")
lag = Gauge("dispatch_lag", "Undelivered messages in the dispatch group")
length = Gauge("dispatch_stream_length", "Retained dispatch messages")


@router.get(
    "/metrics",
    response_class=Response,
    summary="Read Prometheus metrics",
    responses={200: {"content": {"text/plain": {"schema": {"type": "string"}}}}},
)
async def metrics(request: Request) -> Response:
    """
    Read gateway counters, tracking connections, timings and Redis queue gauges on the API
    origin. The combined site keeps this endpoint internal.
    """
    from app.modules.dispatch.queue import GROUP, STREAM

    redis = request.app.state.redis
    try:
        size = await redis.xlen(STREAM)
        groups = await redis.xinfo_groups(STREAM) if size else []
        group: dict[str, int] = next((g for g in groups if g["name"] == GROUP.encode()), {})
        pending.set(group.get("pending", 0))
        lag.set(group.get("lag", size) or 0)
        length.set(size)
    except RedisError:
        for gauge in (pending, lag, length):
            gauge.set(float("nan"))
    return Response(generate_latest(), headers={"Content-Type": CONTENT_TYPE_LATEST})
