from dataclasses import dataclass

from app.config.logging import bind_log_context, get_logger
from app.core.chunker import chunk_markdown
from app.providers.embeddings import EmbeddingProvider
from app.providers.vector_store import ChunkRecord, VectorStore
from app.schemas.course import CoursePayload, IngestResponse, LessonPayload

logger = get_logger(__name__)


@dataclass(frozen=True)
class _PreparedChunk:
    course_id: str
    module_id: str
    lesson_id: str
    language: str
    chunk_index: int
    order: int
    text: str
    course_title: str
    module_title: str
    lesson_title: str


class IngestionService:
    """Chunks, embeds, and indexes pushed course content into the vector store."""

    def __init__(
        self,
        embedder: EmbeddingProvider,
        vector_store: VectorStore,
        *,
        target_tokens: int = 500,
        max_tokens: int = 600,
        overlap_tokens: int = 60,
    ) -> None:
        self._embedder = embedder
        self._vector_store = vector_store
        self._target_tokens = target_tokens
        self._max_tokens = max_tokens
        self._overlap_tokens = overlap_tokens

    def _prepare_lesson_chunks(
        self,
        *,
        course_id: str,
        course_title: str,
        module_id: str,
        module_title: str,
        lesson: LessonPayload,
    ) -> tuple[list[_PreparedChunk], set[str]]:
        """Chunk all non-empty language entries in lesson.content (ignoring objectives/script)."""
        prepared: list[_PreparedChunk] = []
        languages_seen: set[str] = set()

        for language, body in lesson.content.items():
            lang_code = language.strip().lower()
            if not lang_code or not body.strip():
                continue

            chunks = chunk_markdown(
                body,
                target_tokens=self._target_tokens,
                max_tokens=self._max_tokens,
                overlap_tokens=self._overlap_tokens,
            )
            for idx, chunk_body in enumerate(chunks):
                prepared.append(
                    _PreparedChunk(
                        course_id=course_id,
                        module_id=module_id,
                        lesson_id=lesson.lesson_id,
                        language=lang_code,
                        chunk_index=idx,
                        order=lesson.order,
                        text=chunk_body,
                        course_title=course_title,
                        module_title=module_title,
                        lesson_title=lesson.title,
                    )
                )
            if chunks:
                languages_seen.add(lang_code)

        return prepared, languages_seen

    async def _embed_and_build_records(
        self,
        prepared: list[_PreparedChunk],
    ) -> list[ChunkRecord]:
        vectors = await self._embedder.embed_documents([item.text for item in prepared])
        if len(vectors) != len(prepared):
            raise RuntimeError(
                f"Embedding count mismatch: expected {len(prepared)}, got {len(vectors)}"
            )

        return [
            ChunkRecord(
                course_id=item.course_id,
                module_id=item.module_id,
                lesson_id=item.lesson_id,
                language=item.language,
                chunk_index=item.chunk_index,
                order=item.order,
                text=item.text,
                vector=vector,
                course_title=item.course_title,
                module_title=item.module_title,
                lesson_title=item.lesson_title,
            )
            for item, vector in zip(prepared, vectors, strict=True)
        ]

    async def ingest_course(self, course: CoursePayload) -> IngestResponse:
        """Index all lessons and languages in a course, replacing prior chunks."""
        bind_log_context(course_id=course.course_id)

        prepared: list[_PreparedChunk] = []
        lessons_processed = 0
        languages_seen: set[str] = set()

        for module in course.modules:
            for lesson in module.lessons:
                lessons_processed += 1
                lesson_chunks, lesson_langs = self._prepare_lesson_chunks(
                    course_id=course.course_id,
                    course_title=course.title,
                    module_id=module.module_id,
                    module_title=module.title,
                    lesson=lesson,
                )
                prepared.extend(lesson_chunks)
                languages_seen.update(lesson_langs)

        if not prepared:
            logger.info("course_ingest_empty", lessons_processed=lessons_processed)
            return IngestResponse(
                course_id=course.course_id,
                chunks_indexed=0,
                lessons_processed=lessons_processed,
                languages=[],
            )

        records = await self._embed_and_build_records(prepared)
        await self._vector_store.ensure_collection(len(records[0].vector))
        await self._vector_store.delete_by_course(course.course_id)

        written = await self._vector_store.upsert_chunks(records)
        sorted_langs = sorted(languages_seen)
        logger.info(
            "course_ingested",
            lessons_processed=lessons_processed,
            chunks_indexed=written,
            languages=sorted_langs,
        )
        return IngestResponse(
            course_id=course.course_id,
            chunks_indexed=written,
            lessons_processed=lessons_processed,
            languages=sorted_langs,
        )

    async def ingest_lesson(
        self,
        *,
        course_id: str,
        course_title: str,
        module_id: str,
        module_title: str,
        lesson: LessonPayload,
    ) -> int:
        """Index a single lesson idempotently, clearing any stale chunks first."""
        bind_log_context(course_id=course_id, lesson_id=lesson.lesson_id)

        prepared, _ = self._prepare_lesson_chunks(
            course_id=course_id,
            course_title=course_title,
            module_id=module_id,
            module_title=module_title,
            lesson=lesson,
        )
        if not prepared:
            await self._vector_store.delete_by_lesson(lesson.lesson_id)
            return 0

        records = await self._embed_and_build_records(prepared)
        await self._vector_store.ensure_collection(len(records[0].vector))
        await self._vector_store.delete_by_lesson(lesson.lesson_id)
        return await self._vector_store.upsert_chunks(records)

    async def delete_course(self, course_id: str) -> None:
        """Delete all indexed chunks for a course."""
        bind_log_context(course_id=course_id)
        await self._vector_store.delete_by_course(course_id)
