import asyncio
import inspect
from collections.abc import Awaitable

from redis.asyncio import Redis

from app.config.logging import get_logger

logger = get_logger(__name__)


async def await_redis_result[T](value: T | Awaitable[T]) -> T:
    """Resolve redis-py methods typed as Union[T, Awaitable[T]]."""
    if inspect.isawaitable(value):
        return await value
    return value


async def check_redis_and_worker(
    redis_client: Redis,
    *,
    heartbeat_key: str,
    timeout: float = 1.5,
) -> tuple[bool, bool]:
    """Return (redis_ok, worker_ok) within a bounded timeout."""
    try:
        pong = await asyncio.wait_for(
            await_redis_result(redis_client.ping()),
            timeout=timeout,
        )
        if not pong:
            return False, False

        heartbeat_exists = await asyncio.wait_for(
            await_redis_result(redis_client.exists(heartbeat_key)),
            timeout=timeout,
        )
        return True, bool(heartbeat_exists)
    except Exception:
        logger.warning("redis_health_check_failed", exc_info=True)
        return False, False
