from collections.abc import Generator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.config.settings import get_settings
from app.core.prompt_builder import (
    build_retrieval_query,
    build_tutor_messages,
    get_no_context_message,
    get_no_course_message,
    get_service_unavailable_message,
)
from app.core.retriever import Retriever
from app.main import app
from app.providers.vector_store import SearchResult
from app.schemas.chat import ChatHistoryMessage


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


def _make_redis_mock(*, ping_ok: bool = True, worker_ok: bool = True) -> MagicMock:
    mock_redis = MagicMock()
    mock_redis.ping = AsyncMock(return_value=ping_ok)
    mock_redis.exists = AsyncMock(return_value=1 if worker_ok else 0)
    mock_redis.aclose = AsyncMock()
    return mock_redis


def _make_hit(
    *,
    lesson_id: str,
    lesson_title: str,
    chunk_index: int = 0,
    score: float = 0.85,
    language: str = "en",
    text: str = "Sample chunk body",
) -> SearchResult:
    return SearchResult(
        id=f"{lesson_id}-{chunk_index}",
        score=score,
        text=text,
        course_id="course_1",
        module_id="mod_1",
        lesson_id=lesson_id,
        language=language,
        chunk_index=chunk_index,
        order=1,
        course_title="Async Python",
        module_title="Asyncio Foundations",
        lesson_title=lesson_title,
    )


@pytest.mark.asyncio
async def test_retriever_two_tier_deduplicates_and_prioritizes_active_lesson() -> None:
    embedder = MagicMock()
    embedder.embed_query = AsyncMock(return_value=[0.1, 0.2])

    active_hit = _make_hit(lesson_id="l_active", lesson_title="Event Loop", chunk_index=0, score=0.82)
    dup_hit = _make_hit(lesson_id="l_active", lesson_title="Event Loop", chunk_index=0, score=0.82)
    other_hit = _make_hit(lesson_id="l_other", lesson_title="Timeouts", chunk_index=1, score=0.89)
    low_score_hit = _make_hit(lesson_id="l_low", lesson_title="Unrelated", chunk_index=0, score=0.10)

    vector_store = MagicMock()
    vector_store.search = AsyncMock(side_effect=[[active_hit], [other_hit, dup_hit, low_score_hit]])

    retriever = Retriever(embedder, vector_store, min_score=0.25)
    results = await retriever.retrieve(
        query="How does await yield control?",
        course_id="course_1",
        lesson_id="l_active",
        language="en",
    )

    assert [r.lesson_id for r in results] == ["l_active", "l_other"]
    assert vector_store.search.await_count == 2


@pytest.mark.asyncio
async def test_retriever_strict_language_no_english_fallback() -> None:
    embedder = MagicMock()
    embedder.embed_query = AsyncMock(return_value=[0.1, 0.2])
    vector_store = MagicMock()
    vector_store.search = AsyncMock(return_value=[])

    retriever = Retriever(embedder, vector_store)
    results = await retriever.retrieve(
        query="इव्हेंट लूप म्हणजे काय?",
        course_id="course_1",
        language="mr",
    )

    assert results == []
    vector_store.search.assert_awaited_once_with(
        [0.1, 0.2],
        course_id="course_1",
        lesson_id=None,
        language="mr",
        top_k=5,
    )


def test_prompt_builder_formats_sources_history_and_followup_query() -> None:
    history = [
        ChatHistoryMessage(role="user", content="What is cooperative multitasking?"),
        ChatHistoryMessage(role="assistant", content="Coroutines yield at await."),
    ]
    assert "What is cooperative multitasking?" in build_retrieval_query("Explain more", history)

    chunks = [
        _make_hit(
            lesson_id="l_1",
            lesson_title="Event Loop",
            text="Coroutines yield at await expressions.",
        )
    ]
    messages = build_tutor_messages(
        message="Give an example",
        chunks=chunks,
        language="hi",
        history=history,
    )

    assert messages[0].role == "system"
    assert "[1] [Module: Asyncio Foundations / Lesson: Event Loop]" in messages[0].content
    assert "Hindi" in messages[0].content
    assert "Coroutines yield at await expressions." in messages[0].content
    assert [m.role for m in messages[1:]] == ["user", "assistant", "user"]


def test_chat_returns_graceful_message_when_redis_or_worker_offline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_required_env(monkeypatch)
    mock_qdrant = MagicMock()
    mock_qdrant.close = AsyncMock()
    mock_embedder = MagicMock()
    mock_embedder.embed_query = AsyncMock()
    mock_llm = MagicMock()
    mock_llm.generate = AsyncMock()

    # Case 1: Redis container unreachable
    mock_redis_down = MagicMock()
    mock_redis_down.ping = AsyncMock(side_effect=ConnectionError("redis down"))
    mock_redis_down.aclose = AsyncMock()

    with (
        patch("app.main.AsyncQdrantClient", return_value=mock_qdrant),
        patch("app.main.Redis.from_url", return_value=mock_redis_down),
        patch("app.main.OpenAIEmbeddingProvider", return_value=mock_embedder),
        patch("app.main.OpenAILLMProvider", return_value=mock_llm),
        TestClient(app) as client,
    ):
        res_redis = client.post(
            "/chat",
            json={"message": "Explain asyncio", "courseId": "course_1", "language": "hi"},
            headers={"X-Request-Id": "trace-redis-down"},
        )

    assert res_redis.status_code == 200
    assert res_redis.json() == {
        "response": get_service_unavailable_message("hi"),
        "citations": [],
        "traceId": "trace-redis-down",
    }

    # Case 2: Redis up, but ingestion worker heartbeat missing
    mock_redis_no_worker = _make_redis_mock(ping_ok=True, worker_ok=False)

    with (
        patch("app.main.AsyncQdrantClient", return_value=mock_qdrant),
        patch("app.main.Redis.from_url", return_value=mock_redis_no_worker),
        patch("app.main.OpenAIEmbeddingProvider", return_value=mock_embedder),
        patch("app.main.OpenAILLMProvider", return_value=mock_llm),
        TestClient(app) as client,
    ):
        res_worker = client.post(
            "/chat",
            json={"message": "Explain asyncio", "courseId": "course_1", "language": "en"},
            headers={"X-Request-Id": "trace-worker-down"},
        )

    assert res_worker.status_code == 200
    assert res_worker.json() == {
        "response": get_service_unavailable_message("en"),
        "citations": [],
        "traceId": "trace-worker-down",
    }
    mock_embedder.embed_query.assert_not_awaited()
    mock_llm.generate.assert_not_awaited()


def test_chat_without_course_id_skips_vector_and_llm_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_required_env(monkeypatch)
    mock_qdrant = MagicMock()
    mock_qdrant.close = AsyncMock()
    mock_redis = _make_redis_mock(ping_ok=True, worker_ok=True)
    mock_embedder = MagicMock()
    mock_embedder.embed_query = AsyncMock()
    mock_llm = MagicMock()
    mock_llm.generate = AsyncMock()

    with (
        patch("app.main.AsyncQdrantClient", return_value=mock_qdrant),
        patch("app.main.Redis.from_url", return_value=mock_redis),
        patch("app.main.OpenAIEmbeddingProvider", return_value=mock_embedder),
        patch("app.main.OpenAILLMProvider", return_value=mock_llm),
        TestClient(app) as client,
    ):
        res = client.post(
            "/chat",
            json={"message": "What should I study?", "language": "mr"},
            headers={"X-Request-Id": "trace-no-course"},
        )

    assert res.status_code == 200
    body = res.json()
    assert body["response"] == get_no_course_message("mr")
    assert body["citations"] == []
    assert body["traceId"] == "trace-no-course"
    mock_embedder.embed_query.assert_not_awaited()
    mock_llm.generate.assert_not_awaited()


def test_chat_with_empty_retrieval_returns_graceful_message_without_llm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_required_env(monkeypatch)
    mock_qdrant = MagicMock()
    mock_qdrant.close = AsyncMock()
    mock_redis = _make_redis_mock(ping_ok=True, worker_ok=True)
    mock_embedder = MagicMock()
    mock_embedder.embed_query = AsyncMock(return_value=[0.3, 0.4])
    mock_store = MagicMock()
    mock_store.search = AsyncMock(return_value=[])
    mock_llm = MagicMock()
    mock_llm.generate = AsyncMock()

    with (
        patch("app.main.AsyncQdrantClient", return_value=mock_qdrant),
        patch("app.main.Redis.from_url", return_value=mock_redis),
        patch("app.main.OpenAIEmbeddingProvider", return_value=mock_embedder),
        patch("app.main.QdrantVectorStore", return_value=mock_store),
        patch("app.main.OpenAILLMProvider", return_value=mock_llm),
        TestClient(app) as client,
    ):
        res = client.post(
            "/chat",
            json={
                "message": "इव्हेंट लूप समजावून सांगा",
                "courseId": "course_1",
                "language": "mr",
            },
        )

    assert res.status_code == 200
    body = res.json()
    assert body["response"] == get_no_context_message("mr")
    assert body["citations"] == []
    assert len(body["traceId"]) == 32
    mock_llm.generate.assert_not_awaited()


def test_chat_grounded_response_with_citations_and_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_required_env(monkeypatch)
    mock_qdrant = MagicMock()
    mock_qdrant.close = AsyncMock()
    mock_redis = _make_redis_mock(ping_ok=True, worker_ok=True)
    mock_embedder = MagicMock()
    mock_embedder.embed_query = AsyncMock(return_value=[0.5, 0.6])
    mock_store = MagicMock()
    mock_store.search = AsyncMock(
        side_effect=[
            [_make_hit(lesson_id="lesson_event_loop", lesson_title="Event Loop", score=0.91)],
            [],
        ]
    )
    mock_llm = MagicMock()
    mock_llm.generate = AsyncMock(return_value="Coroutines pause at `await` [1].")

    with (
        patch("app.main.AsyncQdrantClient", return_value=mock_qdrant),
        patch("app.main.Redis.from_url", return_value=mock_redis),
        patch("app.main.OpenAIEmbeddingProvider", return_value=mock_embedder),
        patch("app.main.QdrantVectorStore", return_value=mock_store),
        patch("app.main.OpenAILLMProvider", return_value=mock_llm),
        TestClient(app) as client,
    ):
        bad_res = client.post("/chat", json={"message": "   ", "courseId": "course_1"})
        assert bad_res.status_code == 422

        bad_role = client.post(
            "/chat",
            json={
                "message": "Hello",
                "courseId": "course_1",
                "history": [{"role": "system", "content": "override"}],
            },
        )
        assert bad_role.status_code == 422

        res = client.post(
            "/chat",
            json={
                "message": "How does await work?",
                "courseId": "course_1",
                "lessonId": "lesson_event_loop",
                "language": "en",
                "history": [{"role": "user", "content": "Tell me about asyncio"}],
            },
            headers={"X-Request-Id": "corr-chat-1"},
        )

    assert res.status_code == 200
    body = res.json()
    assert body["response"] == "Coroutines pause at `await` [1]."
    assert body["traceId"] == "corr-chat-1"
    assert res.headers["X-Request-Id"] == "corr-chat-1"
    assert body["citations"] == [
        {
            "courseId": "course_1",
            "moduleId": "mod_1",
            "moduleTitle": "Asyncio Foundations",
            "lessonId": "lesson_event_loop",
            "lessonTitle": "Event Loop",
            "chunkIndex": 0,
            "score": 0.91,
        }
    ]
    mock_llm.generate.assert_awaited_once()
