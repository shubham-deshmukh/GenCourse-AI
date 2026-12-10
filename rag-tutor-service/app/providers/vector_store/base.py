from typing import Protocol, runtime_checkable

from pydantic import BaseModel


class ChunkRecord(BaseModel):
    """Vector-ready chunk payload stored in the vector database."""

    course_id: str
    module_id: str
    lesson_id: str
    language: str
    chunk_index: int
    order: int = 0
    text: str
    vector: list[float]
    course_title: str = ""
    module_title: str = ""
    lesson_title: str = ""


class SearchResult(BaseModel):
    """Retrieved chunk returned from similarity search."""

    id: str
    score: float
    text: str
    course_id: str
    module_id: str
    lesson_id: str
    language: str
    chunk_index: int
    order: int = 0
    course_title: str = ""
    module_title: str = ""
    lesson_title: str = ""


@runtime_checkable
class VectorStore(Protocol):
    """Contract for async vector storage and filtered similarity search."""

    async def ensure_collection(self, vector_size: int) -> None:
        """Create the backing collection and required payload indexes if missing."""
        ...

    async def upsert_chunks(self, chunks: list[ChunkRecord]) -> int:
        """Upsert embedded chunks and return the number of points written."""
        ...

    async def search(
        self,
        query_vector: list[float],
        *,
        course_id: str,
        lesson_id: str | None = None,
        language: str | None = None,
        top_k: int = 5,
    ) -> list[SearchResult]:
        """Search chunks filtered by courseId and optional lessonId/language."""
        ...

    async def delete_by_lesson(self, lesson_id: str) -> None:
        """Delete all indexed chunks belonging to a lesson."""
        ...

    async def delete_by_course(self, course_id: str) -> None:
        """Delete all indexed chunks belonging to a course."""
        ...
