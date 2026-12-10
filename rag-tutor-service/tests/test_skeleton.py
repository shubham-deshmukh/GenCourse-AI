import json
from collections.abc import Generator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.dependencies import get_request_id, verify_internal_api_key
from app.config.logging import (
    bind_log_context,
    clear_log_context,
    configure_logging,
    get_logger,
)
from app.config.settings import Settings, get_settings
from app.main import app


@pytest.fixture(autouse=True)
def reset_settings_cache() -> Generator[None, None, None]:
    """Ensure cached settings and structlog context never leak between tests."""
    get_settings.cache_clear()
    clear_log_context()
    yield
    get_settings.cache_clear()
    clear_log_context()


def _set_required_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_BASE_URL", "https://api.openai.com/v1")
    monkeypatch.setenv("LLM_API_KEY", "test-llm-key")
    monkeypatch.setenv("QDRANT_URL", "http://localhost:6333")
    monkeypatch.setenv("EMBEDDING_MODEL", "text-embedding-3-small")
    monkeypatch.setenv("CHAT_MODEL", "gpt-4o-mini")


def test_settings_fails_fast_when_required_vars_missing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pytest.TempPathFactory,
) -> None:
    monkeypatch.chdir(tmp_path)  # type: ignore[arg-type]
    for var in ("LLM_BASE_URL", "LLM_API_KEY", "QDRANT_URL", "EMBEDDING_MODEL", "CHAT_MODEL"):
        monkeypatch.delenv(var, raising=False)

    with pytest.raises(ValidationError):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_settings_loads_required_vars_without_redis_or_internal_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_required_env(monkeypatch)
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("INTERNAL_API_KEY", raising=False)

    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.LLM_BASE_URL == "https://api.openai.com/v1"
    assert settings.LLM_API_KEY == "test-llm-key"
    assert settings.QDRANT_URL == "http://localhost:6333"
    assert settings.EMBEDDING_BASE_URL is None
    assert settings.EMBEDDING_API_KEY is None
    assert settings.REDIS_URL is None
    assert settings.INTERNAL_API_KEY is None


def test_structlog_json_includes_bound_context(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO")
    bind_log_context(trace_id="req-123", course_id="course-1", lesson_id="lesson-2")
    logger = get_logger("tests.logging")
    logger.info("tutor_event", extra_field="ok")

    captured = capsys.readouterr().out.strip().splitlines()
    payload = json.loads(captured[-1])
    assert payload["event"] == "tutor_event"
    assert payload["trace_id"] == "req-123"
    assert payload["course_id"] == "course-1"
    assert payload["lesson_id"] == "lesson-2"
    assert payload["level"] == "info"


def test_health_ok_and_request_id_propagated(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_required_env(monkeypatch)
    mock_qdrant = MagicMock()
    mock_qdrant.get_collections = AsyncMock(return_value=MagicMock(collections=[]))
    mock_qdrant.close = AsyncMock()

    with (
        patch("app.main.AsyncQdrantClient", return_value=mock_qdrant),
        TestClient(app) as client,
    ):
        res = client.get("/health", headers={"X-Request-Id": "trace-abc"})
        assert res.status_code == 200
        assert res.json() == {"status": "ok", "checks": {"qdrant": "ok"}}
        assert res.headers["X-Request-Id"] == "trace-abc"

        res_generated = client.get("/health")
        assert res_generated.status_code == 200
        assert len(res_generated.headers["X-Request-Id"]) == 32

    mock_qdrant.close.assert_awaited_once()


def test_health_returns_503_when_qdrant_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_required_env(monkeypatch)
    mock_qdrant = MagicMock()
    mock_qdrant.get_collections = AsyncMock(side_effect=ConnectionError("qdrant down"))
    mock_qdrant.close = AsyncMock()

    with (
        patch("app.main.AsyncQdrantClient", return_value=mock_qdrant),
        TestClient(app) as client,
    ):
        res = client.get("/health")
        assert res.status_code == 503
        assert res.json() == {"status": "degraded", "checks": {"qdrant": "error"}}

    mock_qdrant.close.assert_awaited_once()


def test_dependencies_verify_internal_api_key_and_request_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_required_env(monkeypatch)
    monkeypatch.setenv("INTERNAL_API_KEY", "super-secret")

    test_app = FastAPI()

    @test_app.get("/protected")
    def protected(
        _: None = Depends(verify_internal_api_key),
        request_id: str = Depends(get_request_id),
    ) -> dict[str, str]:
        return {"request_id": request_id}

    client = TestClient(test_app)
    assert client.get("/protected").status_code == 401
    assert client.get("/protected", headers={"X-Internal-Api-Key": "wrong"}).status_code == 401

    ok_res = client.get(
        "/protected",
        headers={"X-Internal-Api-Key": "super-secret", "X-Request-Id": "corr-42"},
    )
    assert ok_res.status_code == 200
    assert ok_res.json() == {"request_id": "corr-42"}
