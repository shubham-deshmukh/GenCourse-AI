from typing import Protocol, runtime_checkable


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Contract for async text embedding providers."""

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """Embed a batch of document texts into float vectors."""
        ...

    async def embed_query(self, text: str) -> list[float]:
        """Embed a single query string into a float vector."""
        ...
