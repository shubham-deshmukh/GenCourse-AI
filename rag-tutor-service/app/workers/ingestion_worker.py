import asyncio
import json
import os
import signal
import socket
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from qdrant_client import AsyncQdrantClient
from redis.asyncio import Redis
from redis.exceptions import ResponseError

from app.config import (
    bind_log_context,
    clear_log_context,
    configure_logging,
    get_logger,
    get_settings,
)
from app.core.clients import build_openai_clients
from app.core.redis_checks import await_redis_result
from app.providers.embeddings import OpenAIEmbeddingProvider
from app.providers.vector_store import QdrantVectorStore
from app.schemas.course import LessonPayload
from app.services.ingestion_service import IngestionService

logger = get_logger(__name__)


class LessonUpsertedEvent(BaseModel):
    """Payload for a lesson.upserted event on course:ingestion."""

    model_config = ConfigDict(populate_by_name=True)

    course_id: str = Field(..., alias="courseId", min_length=1)
    course_title: str = Field(..., alias="courseTitle", min_length=1)
    module_id: str = Field(..., alias="moduleId", min_length=1)
    module_title: str = Field(..., alias="moduleTitle", min_length=1)
    lesson: LessonPayload


class CourseDeletedEvent(BaseModel):
    """Payload for a course.deleted event on course:ingestion."""

    model_config = ConfigDict(populate_by_name=True)

    course_id: str = Field(..., alias="courseId", min_length=1)


def _default_consumer_name() -> str:
    return f"{socket.gethostname()}-{os.getpid()}"


def _normalize_stream_fields(raw_fields: dict[Any, Any]) -> dict[str, Any]:
    """Decode bytes keys/values from Redis stream entries into str keys."""
    normalized: dict[str, Any] = {}
    for key, value in raw_fields.items():
        str_key = key.decode("utf-8") if isinstance(key, bytes) else str(key)
        norm_val = value.decode("utf-8") if isinstance(value, bytes) else value
        normalized[str_key] = norm_val
    return normalized


def _parse_event_payload(fields: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Extract event name and JSON dictionary payload from a Redis Stream entry."""
    event_type = str(fields.get("event", "")).strip()
    if not event_type:
        raise ValueError("Missing 'event' field in stream entry")

    if "payload" in fields:
        raw_payload = fields["payload"]
        if isinstance(raw_payload, str):
            parsed = json.loads(raw_payload)
        elif isinstance(raw_payload, dict):
            parsed = raw_payload
        else:
            raise ValueError("Unsupported 'payload' field type")
        if not isinstance(parsed, dict):
            raise ValueError("Stream 'payload' JSON must decode to an object")
        return event_type, parsed

    flat_payload: dict[str, Any] = {k: v for k, v in fields.items() if k != "event"}
    if isinstance(flat_payload.get("lesson"), str):
        flat_payload["lesson"] = json.loads(flat_payload["lesson"])
    return event_type, flat_payload


class IngestionWorker:
    """Redis Streams consumer group worker for asynchronous lesson/course indexing."""

    def __init__(
        self,
        redis_client: Redis,
        ingestion_service: IngestionService,
        *,
        stream_name: str = "course:ingestion",
        group_name: str = "rag-ingestion-workers",
        dlq_stream_name: str = "course:ingestion:dlq",
        consumer_name: str | None = None,
        heartbeat_key: str = "rag:worker:heartbeat",
        heartbeat_ttl_seconds: int = 15,
        block_ms: int = 5000,
        batch_size: int = 10,
        claim_idle_ms: int = 60_000,
        max_deliveries: int = 5,
    ) -> None:
        self._redis = redis_client
        self._ingestion_service = ingestion_service
        self._stream_name = stream_name
        self._group_name = group_name
        self._dlq_stream_name = dlq_stream_name
        self._consumer_name = consumer_name or _default_consumer_name()
        self._heartbeat_key = heartbeat_key
        self._heartbeat_ttl_seconds = heartbeat_ttl_seconds
        self._block_ms = block_ms
        self._batch_size = batch_size
        self._claim_idle_ms = claim_idle_ms
        self._max_deliveries = max_deliveries

    async def ensure_group(self) -> None:
        """Create the consumer group and backing stream if they do not exist."""
        try:
            await await_redis_result(
                self._redis.xgroup_create(
                    name=self._stream_name,
                    groupname=self._group_name,
                    id="0",
                    mkstream=True,
                )
            )
            logger.info(
                "ingestion_group_created",
                stream=self._stream_name,
                group=self._group_name,
            )
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    async def refresh_heartbeat(self) -> None:
        """Refresh the worker liveness key in Redis with a short TTL."""
        await await_redis_result(
            self._redis.set(
                self._heartbeat_key,
                datetime.now(UTC).isoformat(),
                ex=self._heartbeat_ttl_seconds,
            )
        )

    async def clear_heartbeat(self) -> None:
        """Delete the worker heartbeat key on graceful shutdown."""
        try:
            await await_redis_result(self._redis.delete(self._heartbeat_key))
        except Exception:
            logger.warning("worker_heartbeat_clear_failed", exc_info=True)

    async def _ack(self, entry_id: str) -> None:
        await await_redis_result(
            self._redis.xack(self._stream_name, self._group_name, entry_id)
        )

    async def _send_to_dlq(
        self,
        entry_id: str,
        fields: dict[str, Any],
        *,
        reason: str,
    ) -> None:
        await await_redis_result(
            self._redis.xadd(
                self._dlq_stream_name,
                {
                    "originalId": entry_id,
                    "reason": reason,
                    "fields": json.dumps(fields, default=str),
                },
            )
        )
        logger.warning(
            "ingestion_event_sent_to_dlq",
            entry_id=entry_id,
            dlq_stream=self._dlq_stream_name,
            reason=reason,
        )

    async def _get_delivery_count(self, entry_id: str) -> int:
        pending = await await_redis_result(
            self._redis.xpending_range(
                name=self._stream_name,
                groupname=self._group_name,
                min=entry_id,
                max=entry_id,
                count=1,
            )
        )
        if pending and isinstance(pending[0], dict):
            return int(pending[0].get("times_delivered", 1))
        return 1

    async def process_entry(
        self,
        entry_id: str,
        fields: dict[str, Any],
        *,
        delivery_count: int = 1,
    ) -> None:
        """Validate, dispatch, and acknowledge a single Redis Stream entry."""
        clear_log_context()
        bind_log_context(stream_entry_id=entry_id)
        try:
            try:
                event_type, payload = _parse_event_payload(fields)
                bind_log_context(event=event_type)

                if event_type == "lesson.upserted":
                    evt = LessonUpsertedEvent.model_validate(payload)
                    await self._ingestion_service.ingest_lesson(
                        course_id=evt.course_id,
                        course_title=evt.course_title,
                        module_id=evt.module_id,
                        module_title=evt.module_title,
                        lesson=evt.lesson,
                    )
                elif event_type == "course.deleted":
                    deleted_evt = CourseDeletedEvent.model_validate(payload)
                    await self._ingestion_service.delete_course(deleted_evt.course_id)
                else:
                    raise ValueError(f"Unsupported event type: {event_type}")
            except (ValueError, json.JSONDecodeError, ValidationError) as exc:
                await self._send_to_dlq(entry_id, fields, reason=f"invalid_payload:{exc}")
                await self._ack(entry_id)
                return

            await self._ack(entry_id)
        except Exception as exc:
            logger.exception("ingestion_event_processing_failed", entry_id=entry_id)
            if delivery_count >= self._max_deliveries:
                await self._send_to_dlq(
                    entry_id,
                    fields,
                    reason=f"max_deliveries_exceeded:{type(exc).__name__}",
                )
                await self._ack(entry_id)
        finally:
            clear_log_context()

    async def _reclaim_pending(self) -> int:
        claimed_resp = await await_redis_result(
            self._redis.xautoclaim(
                name=self._stream_name,
                groupname=self._group_name,
                consumername=self._consumer_name,
                min_idle_time=self._claim_idle_ms,
                start_id="0-0",
                count=self._batch_size,
            )
        )
        if not claimed_resp or len(claimed_resp) < 2:
            return 0

        entries = claimed_resp[1] or []
        processed = 0
        for entry_id, fields in entries:
            if not isinstance(fields, dict):
                continue
            delivery_count = await self._get_delivery_count(entry_id)
            await self.process_entry(entry_id, fields, delivery_count=delivery_count)
            processed += 1
        return processed

    async def run_once(self) -> int:
        """Refresh heartbeat, reclaim idle pending entries, and consume new entries."""
        await self.refresh_heartbeat()
        processed = await self._reclaim_pending()

        streams_resp = await await_redis_result(
            self._redis.xreadgroup(
                groupname=self._group_name,
                consumername=self._consumer_name,
                streams={self._stream_name: ">"},
                count=self._batch_size,
                block=self._block_ms,
            )
        )
        if not streams_resp:
            return processed

        stream_items = (
            list(streams_resp.items())
            if isinstance(streams_resp, dict)
            else list(streams_resp)
        )
        for item in stream_items:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                continue
            _stream_name, entries = item
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, (list, tuple)) or len(entry) != 2:
                    continue
                entry_id, raw_fields = entry
                if not isinstance(raw_fields, dict):
                    continue
                await self.process_entry(
                    str(entry_id),
                    _normalize_stream_fields(raw_fields),
                    delivery_count=1,
                )
                processed += 1

        return processed

    async def run_forever(self, stop_event: asyncio.Event) -> None:
        """Continuously poll Redis Streams until stop_event is set."""
        await self.ensure_group()
        logger.info(
            "ingestion_worker_started",
            stream=self._stream_name,
            group=self._group_name,
            consumer=self._consumer_name,
        )
        try:
            while not stop_event.is_set():
                try:
                    await self.run_once()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("ingestion_worker_loop_error")
                    try:
                        await asyncio.wait_for(stop_event.wait(), timeout=1.0)
                    except TimeoutError:
                        pass
        finally:
            await self.clear_heartbeat()
            logger.info("ingestion_worker_stopped", consumer=self._consumer_name)


async def run_worker() -> None:
    """Entrypoint for running the standalone Redis Streams ingestion worker."""
    settings = get_settings()
    configure_logging(settings.LOG_LEVEL)

    qdrant_client = AsyncQdrantClient(url=settings.QDRANT_URL)
    redis_client = Redis.from_url(
        settings.REDIS_URL,
        decode_responses=True,
        socket_connect_timeout=5.0,
        socket_timeout=None,
    )
    llm_openai_client, embedding_openai_client = build_openai_clients(settings)

    embedder = OpenAIEmbeddingProvider(
        client=embedding_openai_client,
        model=settings.EMBEDDING_MODEL,
        dimensions=settings.EMBEDDING_DIMENSIONS,
    )
    vector_store = QdrantVectorStore(
        client=qdrant_client,
        collection_name=settings.QDRANT_COLLECTION_NAME,
    )
    ingestion_service = IngestionService(embedder=embedder, vector_store=vector_store)

    worker = IngestionWorker(
        redis_client=redis_client,
        ingestion_service=ingestion_service,
        stream_name=settings.INGESTION_STREAM_NAME,
        group_name=settings.INGESTION_GROUP_NAME,
        dlq_stream_name=settings.INGESTION_DLQ_STREAM_NAME,
        heartbeat_key=settings.WORKER_HEARTBEAT_KEY,
        heartbeat_ttl_seconds=settings.WORKER_HEARTBEAT_TTL_SECONDS,
        block_ms=settings.WORKER_BLOCK_MS,
    )

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _request_stop(*_args: Any) -> None:
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _request_stop)
        except NotImplementedError:
            signal.signal(sig, _request_stop)

    try:
        await worker.run_forever(stop_event)
    finally:
        await qdrant_client.close()
        await redis_client.aclose()
        await llm_openai_client.close()
        if embedding_openai_client is not llm_openai_client:
            await embedding_openai_client.close()


if __name__ == "__main__":
    asyncio.run(run_worker())
