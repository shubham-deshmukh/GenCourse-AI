import hashlib
import uuid

from qdrant_client import AsyncQdrantClient, models

from app.config.logging import get_logger
from app.providers.vector_store.base import ChunkRecord, SearchResult

logger = get_logger(__name__)

DEFAULT_COLLECTION_NAME = "course_lessons"
_INDEXED_KEYWORD_FIELDS = ("courseId", "lessonId", "language")


def deterministic_point_id(
    lesson_id: str,
    language: str,
    chunk_index: int,
) -> str:
    """Derive a deterministic UUID from hash(lessonId + language + chunkIndex)."""
    digest = hashlib.sha256(f"{lesson_id}:{language}:{chunk_index}".encode()).digest()
    return str(uuid.UUID(bytes=digest[:16]))


class QdrantVectorStore:
    """Qdrant-backed vector store for indexed course lesson chunks."""

    def __init__(
        self,
        client: AsyncQdrantClient,
        *,
        collection_name: str = DEFAULT_COLLECTION_NAME,
        batch_size: int = 100,
    ) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1")
        self._client = client
        self._collection_name = collection_name
        self._batch_size = batch_size

    async def ensure_collection(self, vector_size: int) -> None:
        """Create the course_lessons collection and keyword indexes if needed."""
        if vector_size < 1:
            raise ValueError("vector_size must be positive")

        exists = await self._client.collection_exists(self._collection_name)
        if not exists:
            await self._client.create_collection(
                collection_name=self._collection_name,
                vectors_config=models.VectorParams(
                    size=vector_size,
                    distance=models.Distance.COSINE,
                ),
            )
            logger.info(
                "qdrant_collection_created",
                collection=self._collection_name,
                vector_size=vector_size,
            )
        else:
            info = await self._client.get_collection(self._collection_name)
            vectors_cfg = info.config.params.vectors
            if isinstance(vectors_cfg, models.VectorParams) and vectors_cfg.size != vector_size:
                raise ValueError(
                    f"Collection '{self._collection_name}' has vector size {vectors_cfg.size}, "
                    f"expected {vector_size}"
                )

        for field_name in _INDEXED_KEYWORD_FIELDS:
            await self._client.create_payload_index(
                collection_name=self._collection_name,
                field_name=field_name,
                field_schema=models.PayloadSchemaType.KEYWORD,
            )

    async def upsert_chunks(self, chunks: list[ChunkRecord]) -> int:
        """Upsert embedded chunks into Qdrant in batches."""
        if not chunks:
            return 0

        await self.ensure_collection(len(chunks[0].vector))

        points = [
            models.PointStruct(
                id=deterministic_point_id(
                    chunk.lesson_id,
                    chunk.language,
                    chunk.chunk_index,
                ),
                vector=chunk.vector,
                payload={
                    "courseId": chunk.course_id,
                    "moduleId": chunk.module_id,
                    "lessonId": chunk.lesson_id,
                    "lessonTitle": chunk.lesson_title,
                    "moduleTitle": chunk.module_title,
                    "courseTitle": chunk.course_title,
                    "order": chunk.order,
                    "language": chunk.language,
                    "chunkIndex": chunk.chunk_index,
                    "text": chunk.text,
                },
            )
            for chunk in chunks
        ]

        for start in range(0, len(points), self._batch_size):
            batch = points[start : start + self._batch_size]
            await self._client.upsert(
                collection_name=self._collection_name,
                points=batch,
                wait=True,
            )

        logger.info(
            "qdrant_chunks_upserted",
            collection=self._collection_name,
            count=len(points),
        )
        return len(points)

    async def search(
        self,
        query_vector: list[float],
        *,
        course_id: str,
        lesson_id: str | None = None,
        language: str | None = None,
        top_k: int = 5,
    ) -> list[SearchResult]:
        """Run filtered cosine similarity search over course lesson chunks."""
        if not await self._client.collection_exists(self._collection_name):
            logger.debug(
                "qdrant_search_skipped_missing_collection",
                collection=self._collection_name,
                course_id=course_id,
            )
            return []

        conditions: list[models.Condition] = [
            models.FieldCondition(
                key="courseId",
                match=models.MatchValue(value=course_id),
            )
        ]
        if lesson_id is not None:
            conditions.append(
                models.FieldCondition(
                    key="lessonId",
                    match=models.MatchValue(value=lesson_id),
                )
            )
        if language is not None:
            conditions.append(
                models.FieldCondition(
                    key="language",
                    match=models.MatchValue(value=language),
                )
            )

        response = await self._client.query_points(
            collection_name=self._collection_name,
            query=query_vector,
            query_filter=models.Filter(must=conditions),
            limit=top_k,
            with_payload=True,
        )

        results: list[SearchResult] = []
        for point in response.points:
            payload = point.payload or {}
            results.append(
                SearchResult(
                    id=str(point.id),
                    score=float(point.score),
                    text=str(payload.get("text", "")),
                    course_id=str(payload.get("courseId", "")),
                    module_id=str(payload.get("moduleId", "")),
                    lesson_id=str(payload.get("lessonId", "")),
                    language=str(payload.get("language", "")),
                    chunk_index=int(payload.get("chunkIndex", 0)),
                    order=int(payload.get("order", 0)),
                    course_title=str(payload.get("courseTitle", "")),
                    module_title=str(payload.get("moduleTitle", "")),
                    lesson_title=str(payload.get("lessonTitle", "")),
                )
            )
        return results

    async def _delete_by_field(self, field_name: str, field_value: str) -> None:
        """Delete all points matching a keyword field if the collection exists."""
        if not await self._client.collection_exists(self._collection_name):
            logger.debug(
                "qdrant_delete_skipped_missing_collection",
                collection=self._collection_name,
                field=field_name,
                value=field_value,
            )
            return

        await self._client.delete(
            collection_name=self._collection_name,
            points_selector=models.FilterSelector(
                filter=models.Filter(
                    must=[
                        models.FieldCondition(
                            key=field_name,
                            match=models.MatchValue(value=field_value),
                        )
                    ]
                )
            ),
            wait=True,
        )

    async def delete_by_lesson(self, lesson_id: str) -> None:
        """Remove all points associated with a given lessonId."""
        await self._delete_by_field("lessonId", lesson_id)
        logger.info(
            "qdrant_lesson_deleted",
            collection=self._collection_name,
            lesson_id=lesson_id,
        )

    async def delete_by_course(self, course_id: str) -> None:
        """Remove all points associated with a given courseId."""
        await self._delete_by_field("courseId", course_id)
        logger.info(
            "qdrant_course_deleted",
            collection=self._collection_name,
            course_id=course_id,
        )
