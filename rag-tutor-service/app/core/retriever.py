import asyncio

from app.config.logging import get_logger
from app.providers.embeddings import EmbeddingProvider
from app.providers.vector_store import SearchResult, VectorStore

logger = get_logger(__name__)


class Retriever:
    """Embeds user queries and retrieves strictly course/language-scoped chunks."""

    def __init__(
        self,
        embedder: EmbeddingProvider,
        vector_store: VectorStore,
        *,
        lesson_top_k: int = 3,
        course_top_k: int = 4,
        final_top_k: int = 5,
        min_score: float = 0.25,
    ) -> None:
        if lesson_top_k < 1 or course_top_k < 1 or final_top_k < 1:
            raise ValueError("top_k parameters must be at least 1")
        self._embedder = embedder
        self._vector_store = vector_store
        self._lesson_top_k = lesson_top_k
        self._course_top_k = course_top_k
        self._final_top_k = final_top_k
        self._min_score = min_score

    async def retrieve(
        self,
        *,
        query: str,
        course_id: str,
        lesson_id: str | None = None,
        language: str = "en",
    ) -> list[SearchResult]:
        """Retrieve relevant chunks strictly filtered by courseId and language.

        When lesson_id is provided, runs a two-tier parallel lookup so active-lesson
        chunks are prioritized alongside supporting chunks from the rest of the course.
        Never falls back to another language when no chunks match.
        """
        # TODO: Check Redis cache for repeated identical queries before embedding.
        query_vector = await self._embedder.embed_query(query)

        if lesson_id:
            lesson_hits, course_hits = await asyncio.gather(
                self._vector_store.search(
                    query_vector,
                    course_id=course_id,
                    lesson_id=lesson_id,
                    language=language,
                    top_k=self._lesson_top_k,
                ),
                self._vector_store.search(
                    query_vector,
                    course_id=course_id,
                    lesson_id=None,
                    language=language,
                    top_k=self._course_top_k,
                ),
            )
            candidates = self._merge_two_tier(lesson_hits, course_hits)
        else:
            candidates = await self._vector_store.search(
                query_vector,
                course_id=course_id,
                lesson_id=None,
                language=language,
                top_k=self._final_top_k,
            )

        filtered = [
            hit for hit in candidates if hit.score >= self._min_score
        ][: self._final_top_k]

        logger.info(
            "retrieval_completed",
            language=language,
            has_lesson_filter=bool(lesson_id),
            candidate_count=len(candidates),
            returned_count=len(filtered),
        )
        return filtered

    @staticmethod
    def _merge_two_tier(
        lesson_hits: list[SearchResult],
        course_hits: list[SearchResult],
    ) -> list[SearchResult]:
        """Prioritize active-lesson hits and append unique course-wide hits."""
        merged: list[SearchResult] = []
        seen_keys: set[tuple[str, str, int]] = set()

        for hit in (*lesson_hits, *course_hits):
            key = (hit.lesson_id, hit.language, hit.chunk_index)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            merged.append(hit)

        return merged
