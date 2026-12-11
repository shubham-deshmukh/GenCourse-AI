import asyncio

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse
from qdrant_client import AsyncQdrantClient
from redis.asyncio import Redis

from app.config.logging import get_logger
from app.config.settings import Settings
from app.core.redis_checks import check_redis_and_worker

router = APIRouter(tags=["Health"])
logger = get_logger(__name__)

_HEALTHCHECK_TIMEOUT_SECONDS = 3.0


async def _check_qdrant(qdrant_client: AsyncQdrantClient) -> bool:
    try:
        await asyncio.wait_for(
            qdrant_client.get_collections(),
            timeout=_HEALTHCHECK_TIMEOUT_SECONDS,
        )
        return True
    except Exception:
        logger.exception("health_check_failed", dependency="qdrant")
        return False


@router.get("/health")
async def health_check(request: Request) -> JSONResponse:
    """Verify connectivity to Qdrant, Redis, and the separate ingestion worker."""
    qdrant_client: AsyncQdrantClient = request.app.state.qdrant_client
    redis_client: Redis = request.app.state.redis_client
    settings: Settings = request.app.state.settings

    qdrant_ok, (redis_ok, worker_ok) = await asyncio.gather(
        _check_qdrant(qdrant_client),
        check_redis_and_worker(
            redis_client,
            heartbeat_key=settings.WORKER_HEARTBEAT_KEY,
            timeout=_HEALTHCHECK_TIMEOUT_SECONDS,
        ),
    )

    checks = {
        "qdrant": "ok" if qdrant_ok else "error",
        "redis": "ok" if redis_ok else "error",
        "ingestion_worker": "ok" if worker_ok else "offline",
    }
    is_healthy = qdrant_ok and redis_ok and worker_ok
    status_code = status.HTTP_200_OK if is_healthy else status.HTTP_503_SERVICE_UNAVAILABLE

    return JSONResponse(
        status_code=status_code,
        content={
            "status": "ok" if is_healthy else "degraded",
            "checks": checks,
        },
    )
