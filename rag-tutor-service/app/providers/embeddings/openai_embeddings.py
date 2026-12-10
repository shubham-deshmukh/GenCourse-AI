from typing import Any

from openai import AsyncOpenAI

from app.config.logging import get_logger

logger = get_logger(__name__)


class OpenAIEmbeddingProvider:
    """Embedding provider backed by any OpenAI-compatible embeddings API."""

    def __init__(
        self,
        client: AsyncOpenAI,
        model: str,
        *,
        batch_size: int = 64,
        dimensions: int | None = None,
    ) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1")
        self._client = client
        self._model = model
        self._batch_size = batch_size
        self._dimensions = dimensions

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """Embed a list of texts in batches, preserving input order."""
        if not texts:
            return []

        vectors: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            batch = texts[start : start + self._batch_size]
            kwargs: dict[str, Any] = {
                "model": self._model,
                "input": batch,
            }
            if self._dimensions is not None:
                kwargs["dimensions"] = self._dimensions

            response = await self._client.embeddings.create(**kwargs)
            ordered = sorted(response.data, key=lambda item: item.index)
            vectors.extend(item.embedding for item in ordered)

        logger.debug("embeddings_generated", model=self._model, count=len(vectors))
        return vectors

    async def embed_query(self, text: str) -> list[float]:
        """Embed a single search query."""
        if not text.strip():
            raise ValueError("Query text must not be empty")
        vectors = await self.embed_documents([text])
        return vectors[0]
