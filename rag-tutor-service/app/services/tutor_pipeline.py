from app.config.logging import bind_log_context, get_logger
from app.core.prompt_builder import (
    build_retrieval_query,
    build_tutor_messages,
    get_no_context_message,
    get_no_course_message,
)
from app.core.retriever import Retriever
from app.providers.llm import LLMProvider
from app.schemas.chat import ChatRequest, ChatResponse, Citation

logger = get_logger(__name__)


class TutorPipeline:
    """Orchestrates retrieval, grounded prompting, and LLM generation for /chat."""

    def __init__(self, retriever: Retriever, llm: LLMProvider) -> None:
        self._retriever = retriever
        self._llm = llm

    async def run(self, request: ChatRequest, *, trace_id: str) -> ChatResponse:
        """Execute the end-to-end RAG tutor pipeline for a chat request."""
        language = request.language.strip().lower() or "en"
        course_id = request.course_id.strip() if request.course_id else None
        lesson_id = request.lesson_id.strip() if request.lesson_id else None

        bind_log_context(course_id=course_id, lesson_id=lesson_id)

        if not course_id:
            logger.info("chat_skipped_no_course", language=language)
            return ChatResponse(
                response=get_no_course_message(language),
                citations=[],
                traceId=trace_id,
            )

        retrieval_query = build_retrieval_query(request.message, request.history)
        chunks = await self._retriever.retrieve(
            query=retrieval_query,
            course_id=course_id,
            lesson_id=lesson_id,
            language=language,
        )

        if not chunks:
            logger.info("chat_skipped_no_context", language=language)
            return ChatResponse(
                response=get_no_context_message(language),
                citations=[],
                traceId=trace_id,
            )

        messages = build_tutor_messages(
            message=request.message,
            chunks=chunks,
            language=language,
            history=request.history,
        )
        answer = await self._llm.generate(messages)

        citations = [
            Citation(
                courseId=chunk.course_id,
                moduleId=chunk.module_id,
                moduleTitle=chunk.module_title,
                lessonId=chunk.lesson_id,
                lessonTitle=chunk.lesson_title,
                chunkIndex=chunk.chunk_index,
                score=chunk.score,
            )
            for chunk in chunks
        ]

        logger.info("chat_completed", language=language, citation_count=len(citations))
        return ChatResponse(
            response=answer,
            citations=citations,
            traceId=trace_id,
        )
