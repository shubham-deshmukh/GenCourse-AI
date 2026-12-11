from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from qdrant_client import AsyncQdrantClient
from redis.asyncio import Redis

from app.api.dependencies import resolve_request_id
from app.api.routes import chat_router, health_router, ingest_router
from app.config import (
    bind_log_context,
    clear_log_context,
    configure_logging,
    get_logger,
    get_settings,
)
from app.core.clients import build_openai_clients
from app.providers.embeddings import OpenAIEmbeddingProvider
from app.providers.llm import OpenAILLMProvider
from app.providers.vector_store import QdrantVectorStore

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    """Initialize and clean up pooled async service clients and providers."""
    settings = get_settings()
    configure_logging(settings.LOG_LEVEL)

    qdrant_client = AsyncQdrantClient(url=settings.QDRANT_URL)
    redis_client = Redis.from_url(
        settings.REDIS_URL,
        decode_responses=True,
        socket_connect_timeout=3.0,
        socket_timeout=3.0,
    )
    llm_openai_client, embedding_openai_client = build_openai_clients(settings)

    embedder = OpenAIEmbeddingProvider(
        client=embedding_openai_client,
        model=settings.EMBEDDING_MODEL,
        dimensions=settings.EMBEDDING_DIMENSIONS,
    )
    vector_store = QdrantVectorStore(
        client=qdrant_client,
        collection_name=settings.QDRANT_COLLECTION_NAME,
    )
    llm = OpenAILLMProvider(
        client=llm_openai_client,
        model=settings.CHAT_MODEL,
    )

    app.state.settings = settings
    app.state.qdrant_client = qdrant_client
    app.state.redis_client = redis_client
    app.state.embedder = embedder
    app.state.vector_store = vector_store
    app.state.llm = llm

    if settings.EMBEDDING_DIMENSIONS is not None:
        try:
            await vector_store.ensure_collection(settings.EMBEDDING_DIMENSIONS)
        except Exception:
            logger.warning("qdrant_startup_ensure_collection_skipped", exc_info=True)

    logger.info("service_starting", app_name=settings.APP_NAME, qdrant_url=settings.QDRANT_URL)
    try:
        yield
    finally:
        logger.info("service_stopping", app_name=settings.APP_NAME)
        await qdrant_client.close()
        await redis_client.aclose()
        await llm_openai_client.close()
        if embedding_openai_client is not llm_openai_client:
            await embedding_openai_client.close()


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
app.include_router(ingest_router)
app.include_router(chat_router)

# TODO: Mount non-health routers with `dependencies=[Depends(verify_internal_api_key)]`
# once calling from gencourse-backend instead of local direct testing.
