# ADDED: Let callers decide whether an interrupted command is safe to repeat.
from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff

from app.core.config import Settings


def tracking_channel(redis: Redis) -> str:
    # Redis Pub/Sub spans all logical databases on a server.
    return f"evt:tracking:{redis.connection_pool.connection_kwargs.get('db', 0)}"


def redis_client(settings: Settings) -> Redis:
    return Redis.from_url(
        settings.redis_url.get_secret_value(),
        socket_connect_timeout=2,
        socket_timeout=2,
        retry=Retry(NoBackoff(), 0),
    )
