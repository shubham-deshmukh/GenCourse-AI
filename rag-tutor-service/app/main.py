from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from qdrant_client import AsyncQdrantClient

from app.api.dependencies import resolve_request_id
from app.api.routes import health_router
from app.config import bind_log_context, clear_log_context, configure_logging, get_logger, get_settings

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Initialize and clean up pooled async service clients."""
    settings = get_settings()
    configure_logging(settings.LOG_LEVEL)

    qdrant_client = AsyncQdrantClient(url=settings.QDRANT_URL)
    app.state.settings = settings
    app.state.qdrant_client = qdrant_client

    # TODO: Initialize redis.asyncio.Redis (from settings.REDIS_URL) and
    # openai.AsyncOpenAI (using settings.LLM_BASE_URL / settings.LLM_API_KEY) here once configured.

    logger.info("service_starting", app_name=settings.APP_NAME, qdrant_url=settings.QDRANT_URL)
    try:
        yield
    finally:
        logger.info("service_stopping", app_name=settings.APP_NAME)
        await qdrant_client.close()


app = FastAPI(
    title="GenCourse RAG Tutor Service",
    lifespan=lifespan,
)


@app.middleware("http")
async def request_context_middleware(
    request: Request,
    call_next: Callable[[Request], Awaitable[Response]],
) -> Response:
    """Bind X-Request-Id as trace_id for structured logging on every request."""
    clear_log_context()
    request_id = resolve_request_id(request.headers.get("X-Request-Id"))
    request.state.request_id = request_id
    bind_log_context(trace_id=request_id)
    try:
        response = await call_next(request)
        response.headers["X-Request-Id"] = request_id
        return response
    finally:
        clear_log_context()


app.include_router(health_router)

# TODO: Mount non-health routers with `dependencies=[Depends(verify_internal_api_key)]`
# once calling from gencourse-backend instead of local direct testing.
