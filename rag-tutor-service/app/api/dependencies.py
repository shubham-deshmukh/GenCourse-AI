import hmac
import uuid
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request, status
from redis.asyncio import Redis

from app.config.logging import bind_log_context
from app.config.settings import Settings, get_settings
from app.providers.embeddings import EmbeddingProvider
from app.providers.llm import LLMProvider
from app.providers.vector_store import VectorStore


def resolve_request_id(x_request_id: str | None) -> str:
    """Normalize an incoming X-Request-Id or generate a new trace ID."""
    request_id = x_request_id.strip() if x_request_id else ""
    return request_id or uuid.uuid4().hex


def get_request_id(
    x_request_id: Annotated[str | None, Header(alias="X-Request-Id")] = None,
) -> str:
    """Extract X-Request-Id from the incoming request or generate a fresh trace ID."""
    request_id = resolve_request_id(x_request_id)
    bind_log_context(trace_id=request_id)
    return request_id


def get_trace_id(request: Request) -> str:
    """Return the request's correlated trace ID set by request middleware."""
    existing = getattr(request.state, "request_id", None)
    if isinstance(existing, str) and existing:
        return existing
    request_id = resolve_request_id(request.headers.get("X-Request-Id"))
    bind_log_context(trace_id=request_id)
    return request_id


def verify_internal_api_key(
    settings: Annotated[Settings, Depends(get_settings)],
    x_internal_api_key: Annotated[str | None, Header(alias="X-Internal-Api-Key")] = None,
) -> None:
    """Validate X-Internal-Api-Key so only gencourse-backend can call protected routes.

    TODO: Wire this dependency onto non-health routers when integrating with gencourse-backend.
    """
    expected_key = settings.INTERNAL_API_KEY
    if not expected_key:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal API key is not configured on the service.",
        )
    if not x_internal_api_key or not hmac.compare_digest(x_internal_api_key, expected_key):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing internal API key.",
        )


def get_embedder(request: Request) -> EmbeddingProvider:
    """Return the pooled EmbeddingProvider from application state."""
    return request.app.state.embedder


def get_vector_store(request: Request) -> VectorStore:
    """Return the pooled VectorStore from application state."""
    return request.app.state.vector_store


def get_llm(request: Request) -> LLMProvider:
    """Return the pooled LLMProvider from application state."""
    return request.app.state.llm


def get_redis(request: Request) -> Redis:
    """Return the pooled async Redis client from application state."""
    return request.app.state.redis_client
