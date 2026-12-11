from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables or .env file.

    Fails fast on startup when required environment variables are missing or empty.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    APP_NAME: str = "rag-tutor-service"
    LOG_LEVEL: str = "INFO"

    # Required core configuration (fail fast if missing or blank)
    LLM_BASE_URL: str = Field(..., min_length=1)
    LLM_API_KEY: str = Field(..., min_length=1)
    QDRANT_URL: str = Field(..., min_length=1)
    REDIS_URL: str = Field(..., min_length=1)
    EMBEDDING_MODEL: str = Field(..., min_length=1)
    CHAT_MODEL: str = Field(..., min_length=1)

    # Optional separate endpoint/key if embeddings use a different OpenAI-compatible provider
    EMBEDDING_BASE_URL: str | None = None
    EMBEDDING_API_KEY: str | None = None
    EMBEDDING_DIMENSIONS: int | None = Field(default=None, ge=1)

    QDRANT_COLLECTION_NAME: str = "course_lessons"

    # Redis Streams ingestion worker settings
    INGESTION_STREAM_NAME: str = "course:ingestion"
    INGESTION_GROUP_NAME: str = "rag-ingestion-workers"
    INGESTION_DLQ_STREAM_NAME: str = "course:ingestion:dlq"
    WORKER_HEARTBEAT_KEY: str = "rag:worker:heartbeat"
    WORKER_HEARTBEAT_TTL_SECONDS: int = Field(default=15, ge=5)
    WORKER_BLOCK_MS: int = Field(default=5000, ge=500)

    # TODO: Make INTERNAL_API_KEY required once backend-to-service auth is enforced.
    INTERNAL_API_KEY: str | None = None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Settings instance, validating required env vars on first call."""
    return Settings()  # type: ignore[call-arg]
