import json
from collections.abc import Generator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.config.settings import get_settings
from app.core.chunker import chunk_markdown, count_tokens
from app.main import app
from app.schemas.course import LessonPayload
from app.services.ingestion_service import IngestionService

FIXTURE_PATH = Path(__file__).resolve().parent.parent / "fixtures" / "sample_course.json"


@pytest.fixture(autouse=True)
def reset_settings_cache() -> Generator[None, None, None]:
    """Reset cached settings before and after each test."""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _set_required_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_BASE_URL", "https://api.openai.com/v1")
    monkeypatch.setenv("LLM_API_KEY", "test-llm-key")
    monkeypatch.setenv("QDRANT_URL", "http://localhost:6333")
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")
    monkeypatch.setenv("EMBEDDING_MODEL", "text-embedding-3-small")
    monkeypatch.setenv("CHAT_MODEL", "gpt-4o-mini")


def test_chunk_markdown_splits_by_headings_and_keeps_code_blocks_intact() -> None:
    markdown = (
        "## Section One\n\n"
        + ("Asyncio coordinates I/O tasks cleanly without thread contention. " * 22).strip()
        + "\n\n```python\n"
        + "# Not a markdown heading\n"
        + "async def example() -> int:\n"
        + "    return 42\n"
        + "```\n\n"
        + "### Subsection A\n\n"
        + ("Another focused explanation paragraph for retrieval quality. " * 18).strip()
    )

    chunks = chunk_markdown(markdown, target_tokens=160, max_tokens=220, overlap_tokens=30)
    assert len(chunks) >= 3
    assert all(count_tokens(c) <= 220 for c in chunks)

    # Code fence must stay intact inside a single chunk and '# Not a markdown heading'
    # must not be split into its own heading section.
    code_chunks = [c for c in chunks if "# Not a markdown heading" in c]
    assert len(code_chunks) == 1
    assert "```python" in code_chunks[0]
    assert "return 42\n```" in code_chunks[0]


def test_ingest_and_delete_course_with_sample_fixture(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_required_env(monkeypatch)
    course_json = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))

    mock_qdrant = MagicMock()
    mock_qdrant.collection_exists = AsyncMock(return_value=True)
    mock_qdrant.get_collection = AsyncMock(
        return_value=MagicMock(config=MagicMock(params=MagicMock(vectors=None)))
    )
    mock_qdrant.create_payload_index = AsyncMock()
    mock_qdrant.delete = AsyncMock()
    mock_qdrant.upsert = AsyncMock()
    mock_qdrant.close = AsyncMock()

    captured_texts: list[str] = []

    async def _fake_embed_documents(texts: list[str]) -> list[list[float]]:
        captured_texts.extend(texts)
        return [[0.1, 0.2, 0.3, 0.4] for _ in texts]

    mock_embedder = MagicMock()
    mock_embedder.embed_documents = AsyncMock(side_effect=_fake_embed_documents)
    mock_redis = MagicMock()
    mock_redis.aclose = AsyncMock()

    with (
        patch("app.main.AsyncQdrantClient", return_value=mock_qdrant),
        patch("app.main.Redis.from_url", return_value=mock_redis),
        patch("app.main.OpenAIEmbeddingProvider", return_value=mock_embedder),
        TestClient(app) as client,
    ):
        res = client.post("/ingest", json=course_json)
        assert res.status_code == 200
        body = res.json()
        assert body["course_id"] == "course_python_async_101"
        assert body["lessons_processed"] == 4
        assert body["languages"] == ["en", "hi", "mr"]
        assert body["chunks_indexed"] >= 6

        # Objectives and script must not be indexed into vector chunks.
        joined = "\n".join(captured_texts)
        assert "Welcome to Asyncio Foundations." not in joined
        assert "Explain cooperative multitasking in asyncio" not in joined

        del_res = client.delete("/courses/course_python_async_101")
        assert del_res.status_code == 204
        assert mock_qdrant.delete.await_count == 2


@pytest.mark.asyncio
async def test_ingest_lesson_deletes_stale_lesson_chunks_before_upsert() -> None:
    embedder = MagicMock()
    embedder.embed_documents = AsyncMock(return_value=[[0.5, 0.6]])
    vector_store = MagicMock()
    vector_store.ensure_collection = AsyncMock()
    vector_store.delete_by_lesson = AsyncMock()
    vector_store.upsert_chunks = AsyncMock(return_value=1)

    service = IngestionService(embedder, vector_store)
    lesson = LessonPayload(
        lessonId="lesson_1",
        title="Intro",
        order=3,
        objectives=["Should be ignored"],
        content={"en": "## Intro\n\nClean content."},
        script="Should also be ignored",
    )

    written = await service.ingest_lesson(
        course_id="course_1",
        course_title="Course",
        module_id="mod_1",
        module_title="Module",
        lesson=lesson,
    )
    assert written == 1
    vector_store.delete_by_lesson.assert_awaited_once_with("lesson_1")
    await_args = vector_store.upsert_chunks.await_args
    assert await_args is not None
    records = await_args.args[0]
    assert len(records) == 1
    assert records[0].order == 3
    assert "Should be ignored" not in records[0].text
    assert "Should also be ignored" not in records[0].text
