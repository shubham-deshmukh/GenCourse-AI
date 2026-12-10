from typing import Annotated

from fastapi import APIRouter, Depends, status

from app.api.dependencies import get_embedder, get_llm, get_trace_id, get_vector_store
from app.core.retriever import Retriever
from app.providers.embeddings import EmbeddingProvider
from app.providers.llm import LLMProvider
from app.providers.vector_store import VectorStore
from app.schemas.chat import ChatRequest, ChatResponse
from app.services.tutor_pipeline import TutorPipeline

router = APIRouter(tags=["Chat"])


def _get_tutor_pipeline(
    embedder: Annotated[EmbeddingProvider, Depends(get_embedder)],
    vector_store: Annotated[VectorStore, Depends(get_vector_store)],
    llm: Annotated[LLMProvider, Depends(get_llm)],
) -> TutorPipeline:
    retriever = Retriever(embedder=embedder, vector_store=vector_store)
    return TutorPipeline(retriever=retriever, llm=llm)


@router.post("/chat", response_model=ChatResponse, status_code=status.HTTP_200_OK)
async def chat_with_tutor(
    payload: ChatRequest,
    trace_id: Annotated[str, Depends(get_trace_id)],
    pipeline: Annotated[TutorPipeline, Depends(_get_tutor_pipeline)],
) -> ChatResponse:
    """Answer a student question grounded in indexed course lesson chunks."""
    return await pipeline.run(payload, trace_id=trace_id)
