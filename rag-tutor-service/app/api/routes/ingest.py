from typing import Annotated

from fastapi import APIRouter, Depends, Response, status

from app.api.dependencies import get_embedder, get_vector_store
from app.providers.embeddings import EmbeddingProvider
from app.providers.vector_store import VectorStore
from app.schemas.course import CoursePayload, IngestResponse
from app.services.ingestion_service import IngestionService

router = APIRouter(tags=["Ingestion"])


def _get_ingestion_service(
    embedder: Annotated[EmbeddingProvider, Depends(get_embedder)],
    vector_store: Annotated[VectorStore, Depends(get_vector_store)],
) -> IngestionService:
    return IngestionService(embedder=embedder, vector_store=vector_store)


@router.post("/ingest", response_model=IngestResponse, status_code=status.HTTP_200_OK)
async def ingest_course(
    payload: CoursePayload,
    service: Annotated[IngestionService, Depends(_get_ingestion_service)],
) -> IngestResponse:
    """Chunk, embed, and upsert all lessons for a pushed course."""
    return await service.ingest_course(payload)


@router.delete("/courses/{course_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_course_index(
    course_id: str,
    service: Annotated[IngestionService, Depends(_get_ingestion_service)],
) -> Response:
    """Delete all indexed chunks belonging to a course."""
    await service.delete_course(course_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
