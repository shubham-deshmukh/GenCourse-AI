import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from redis.exceptions import ResponseError

from app.workers.ingestion_worker import IngestionWorker


def _make_worker_mocks() -> tuple[MagicMock, MagicMock]:
    redis_mock = MagicMock()
    redis_mock.xgroup_create = AsyncMock(return_value=True)
    redis_mock.set = AsyncMock(return_value=True)
    redis_mock.delete = AsyncMock(return_value=1)
    redis_mock.xack = AsyncMock(return_value=1)
    redis_mock.xadd = AsyncMock(return_value="1-0")
    redis_mock.xautoclaim = AsyncMock(return_value=["0-0", [], []])
    redis_mock.xpending_range = AsyncMock(return_value=[])
    redis_mock.xreadgroup = AsyncMock(return_value=[])

    ingestion_mock = MagicMock()
    ingestion_mock.ingest_lesson = AsyncMock(return_value=2)
    ingestion_mock.delete_course = AsyncMock()
    return redis_mock, ingestion_mock


@pytest.mark.asyncio
async def test_worker_ensure_group_ignores_busygroup() -> None:
    redis_mock, ingestion_mock = _make_worker_mocks()
    redis_mock.xgroup_create = AsyncMock(
        side_effect=ResponseError("BUSYGROUP Consumer Group name already exists")
    )
    worker = IngestionWorker(redis_mock, ingestion_mock)
    await worker.ensure_group()


@pytest.mark.asyncio
async def test_worker_run_once_processes_lesson_upserted_and_course_deleted() -> None:
    redis_mock, ingestion_mock = _make_worker_mocks()
    lesson_payload = json.dumps(
        {
            "courseId": "c1",
            "courseTitle": "Async Python",
            "moduleId": "m1",
            "moduleTitle": "Foundations",
            "lesson": {
                "lessonId": "l1",
                "title": "Event Loop",
                "order": 1,
                "content": {"en": "## Loop\n\nContent."},
            },
        }
    )
    delete_payload = json.dumps({"courseId": "c1"})
    redis_mock.xreadgroup = AsyncMock(
        return_value=[
            [
                "course:ingestion",
                [
                    ("1700-0", {"event": "lesson.upserted", "payload": lesson_payload}),
                    ("1700-1", {"event": "course.deleted", "payload": delete_payload}),
                ],
            ]
        ]
    )

    worker = IngestionWorker(redis_mock, ingestion_mock, consumer_name="worker-test")
    processed = await worker.run_once()

    assert processed == 2
    redis_mock.set.assert_awaited_once()
    ingestion_mock.ingest_lesson.assert_awaited_once()
    ingestion_mock.delete_course.assert_awaited_once_with("c1")
    assert redis_mock.xack.await_count == 2


@pytest.mark.asyncio
async def test_worker_sends_invalid_payload_to_dlq_and_acks() -> None:
    redis_mock, ingestion_mock = _make_worker_mocks()
    worker = IngestionWorker(redis_mock, ingestion_mock)

    await worker.process_entry("1700-9", {"event": "lesson.upserted", "payload": "{bad-json"})

    redis_mock.xadd.assert_awaited_once()
    dlq_args = redis_mock.xadd.await_args
    assert dlq_args is not None
    assert dlq_args.args[0] == "course:ingestion:dlq"
    assert dlq_args.args[1]["originalId"] == "1700-9"
    redis_mock.xack.assert_awaited_once_with("course:ingestion", "rag-ingestion-workers", "1700-9")
    ingestion_mock.ingest_lesson.assert_not_awaited()


@pytest.mark.asyncio
async def test_worker_leaves_transient_error_unacked_until_max_deliveries() -> None:
    redis_mock, ingestion_mock = _make_worker_mocks()
    ingestion_mock.delete_course = AsyncMock(side_effect=ConnectionError("qdrant timeout"))
    worker = IngestionWorker(redis_mock, ingestion_mock, max_deliveries=3)

    # First attempt: keep un-acked for retry
    await worker.process_entry(
        "1700-2",
        {"event": "course.deleted", "payload": json.dumps({"courseId": "c1"})},
        delivery_count=1,
    )
    redis_mock.xack.assert_not_awaited()
    redis_mock.xadd.assert_not_awaited()

    # Reached max_deliveries: move to DLQ and ack
    await worker.process_entry(
        "1700-2",
        {"event": "course.deleted", "payload": json.dumps({"courseId": "c1"})},
        delivery_count=3,
    )
    redis_mock.xadd.assert_awaited_once()
    redis_mock.xack.assert_awaited_once_with("course:ingestion", "rag-ingestion-workers", "1700-2")
