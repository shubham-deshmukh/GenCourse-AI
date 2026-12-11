from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from qdrant_client import models

from app.providers.embeddings import OpenAIEmbeddingProvider
from app.providers.llm import ChatMessage, OpenAILLMProvider
from app.providers.vector_store import ChunkRecord, QdrantVectorStore
from app.providers.vector_store.qdrant_store import deterministic_point_id


@pytest.mark.asyncio
async def test_openai_embedding_provider_batches_and_preserves_order() -> None:
    mock_client = MagicMock()
    mock_client.embeddings = MagicMock()
    mock_client.embeddings.create = AsyncMock(
        side_effect=[
            SimpleNamespace(
                data=[
                    SimpleNamespace(index=1, embedding=[0.2, 0.2]),
                    SimpleNamespace(index=0, embedding=[0.1, 0.1]),
                ]
            ),
            SimpleNamespace(
                data=[
                    SimpleNamespace(index=0, embedding=[0.3, 0.3]),
                ]
            ),
            SimpleNamespace(
                data=[
                    SimpleNamespace(index=0, embedding=[0.4, 0.4]),
                ]
            ),
        ]
    )

    provider = OpenAIEmbeddingProvider(mock_client, "text-embedding-3-small", batch_size=2)
    assert await provider.embed_documents([]) == []

    vectors = await provider.embed_documents(["a", "b", "c"])
    assert vectors == [[0.1, 0.1], [0.2, 0.2], [0.3, 0.3]]
    assert mock_client.embeddings.create.await_count == 2

    query_vec = await provider.embed_query("what is asyncio?")
    assert query_vec == [0.4, 0.4]


@pytest.mark.asyncio
async def test_openai_embedding_provider_embed_query_rejects_blank() -> None:
    provider = OpenAIEmbeddingProvider(MagicMock(), "text-embedding-3-small")
    with pytest.raises(ValueError, match="empty"):
        await provider.embed_query("   ")


@pytest.mark.asyncio
async def test_qdrant_store_ensure_collection_and_indexes() -> None:
    mock_qdrant = MagicMock()
    mock_qdrant.collection_exists = AsyncMock(return_value=False)
    mock_qdrant.create_collection = AsyncMock()
    mock_qdrant.create_payload_index = AsyncMock()

    store = QdrantVectorStore(mock_qdrant)
    await store.ensure_collection(1536)

    mock_qdrant.create_collection.assert_awaited_once()
    indexed_fields = [
        call.kwargs["field_name"] for call in mock_qdrant.create_payload_index.await_args_list
    ]
    assert indexed_fields == ["courseId", "lessonId", "language"]


@pytest.mark.asyncio
async def test_qdrant_store_fails_on_vector_dimension_mismatch() -> None:
    mock_qdrant = MagicMock()
    mock_qdrant.collection_exists = AsyncMock(return_value=True)
    mock_qdrant.get_collection = AsyncMock(
        return_value=SimpleNamespace(
            config=SimpleNamespace(
                params=SimpleNamespace(
                    vectors=models.VectorParams(size=768, distance=models.Distance.COSINE)
                )
            )
        )
    )

    store = QdrantVectorStore(mock_qdrant)
    with pytest.raises(ValueError, match="768"):
        await store.ensure_collection(1536)


@pytest.mark.asyncio
async def test_qdrant_store_upsert_search_and_delete() -> None:
    mock_qdrant = MagicMock()
    mock_qdrant.collection_exists = AsyncMock(return_value=True)
    mock_qdrant.get_collection = AsyncMock(
        return_value=SimpleNamespace(
            config=SimpleNamespace(
                params=SimpleNamespace(
                    vectors=models.VectorParams(size=3, distance=models.Distance.COSINE)
                )
            )
        )
    )
    mock_qdrant.create_payload_index = AsyncMock()
    mock_qdrant.upsert = AsyncMock()
    mock_qdrant.delete = AsyncMock()
    mock_qdrant.query_points = AsyncMock(
        return_value=SimpleNamespace(
            points=[
                SimpleNamespace(
                    id="pt-1",
                    score=0.92,
                    payload={
                        "text": "Asyncio event loop",
                        "courseId": "c1",
                        "moduleId": "m1",
                        "lessonId": "l1",
                        "language": "en",
                        "chunkIndex": 0,
                        "courseTitle": "Async Python",
                        "moduleTitle": "Foundations",
                        "lessonTitle": "Event Loop",
                    },
                )
            ]
        )
    )

    store = QdrantVectorStore(mock_qdrant)
    chunk = ChunkRecord(
        course_id="c1",
        module_id="m1",
        lesson_id="l1",
        language="en",
        chunk_index=0,
        order=2,
        text="Asyncio event loop",
        vector=[0.1, 0.2, 0.3],
        course_title="Async Python",
        module_title="Foundations",
        lesson_title="Event Loop",
    )
    written = await store.upsert_chunks([chunk])
    assert written == 1
    mock_qdrant.upsert.assert_awaited_once()
    await_args = mock_qdrant.upsert.await_args
    assert await_args is not None
    upserted_point = await_args.kwargs["points"][0]
    assert upserted_point.id == deterministic_point_id("l1", "en", 0)
    assert upserted_point.payload["order"] == 2

    results = await store.search(
        [0.1, 0.2, 0.3],
        course_id="c1",
        lesson_id="l1",
        language="en",
        top_k=3,
    )
    assert len(results) == 1
    assert results[0].score == pytest.approx(0.92)
    assert results[0].lesson_id == "l1"

    await store.delete_by_lesson("l1")
    await store.delete_by_course("c1")
    assert mock_qdrant.delete.await_count == 2


@pytest.mark.asyncio
async def test_openai_llm_provider_generate_and_stream() -> None:
    async def _fake_stream():
        for text in ("Hello", " ", "world"):
            yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=text))])

    mock_client = MagicMock()
    mock_client.chat = MagicMock()
    mock_client.chat.completions = MagicMock()
    mock_client.chat.completions.create = AsyncMock(
        side_effect=[
            SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="Done"))]),
            _fake_stream(),
        ]
    )

    llm = OpenAILLMProvider(mock_client, "gpt-4o-mini")
    messages = [ChatMessage(role="user", content="Hi")]

    reply = await llm.generate(messages)
    assert reply == "Done"

    chunks = [part async for part in llm.stream(messages)]
    assert "".join(chunks) == "Hello world"
