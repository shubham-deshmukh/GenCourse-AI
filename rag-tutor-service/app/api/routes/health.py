import asyncio

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse
from qdrant_client import AsyncQdrantClient

from app.config.logging import get_logger

router = APIRouter(tags=["Health"])
logger = get_logger(__name__)

_HEALTHCHECK_TIMEOUT_SECONDS = 3.0


@router.get("/health")
async def health_check(request: Request) -> JSONResponse:
    """Verify connectivity to required backing services (Qdrant for now)."""
    qdrant_client: AsyncQdrantClient = request.app.state.qdrant_client
    checks: dict[str, str] = {}

    try:
        await asyncio.wait_for(
            qdrant_client.get_collections(),
            timeout=_HEALTHCHECK_TIMEOUT_SECONDS,
        )
        checks["qdrant"] = "ok"
    except Exception:
        logger.error("health_check_failed", dependency="qdrant", exc_info=True)
        checks["qdrant"] = "error"

    # TODO: Add Redis ping check once Redis is configured and added to lifespan.

    is_healthy = all(value == "ok" for value in checks.values())
    status_code = status.HTTP_200_OK if is_healthy else status.HTTP_503_SERVICE_UNAVAILABLE
    return JSONResponse(
        status_code=status_code,
        content={
            "status": "ok" if is_healthy else "degraded",
            "checks": checks,
        },
    )
