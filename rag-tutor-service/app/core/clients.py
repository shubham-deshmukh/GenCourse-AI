from openai import AsyncOpenAI

from app.config.settings import Settings


def build_openai_clients(settings: Settings) -> tuple[AsyncOpenAI, AsyncOpenAI]:
    """Create pooled AsyncOpenAI clients for chat and embeddings.

    Reuses a single client when embeddings share the LLM endpoint and API key.
    """
    llm_client = AsyncOpenAI(
        base_url=settings.LLM_BASE_URL,
        api_key=settings.LLM_API_KEY,
    )
    if settings.EMBEDDING_BASE_URL or settings.EMBEDDING_API_KEY:
        embedding_client = AsyncOpenAI(
            base_url=settings.EMBEDDING_BASE_URL or settings.LLM_BASE_URL,
            api_key=settings.EMBEDDING_API_KEY or settings.LLM_API_KEY,
        )
    else:
        embedding_client = llm_client
    return llm_client, embedding_client
