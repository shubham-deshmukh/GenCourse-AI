# GenCourse AI - RAG Tutor Service

FastAPI microservice and Redis Streams worker powering retrieval-augmented tutoring for GenCourse AI. It chunks multilingual course lessons (`en`, `hi`, `mr`), indexes embeddings into Qdrant, consumes asynchronous ingestion events from Redis Streams, and serves grounded `/chat` responses with source citations.

---

## Architecture

- **API Server (`app.main:app`):** Exposes `/health`, `/ingest`, `DELETE /courses/{course_id}`, and `/chat` with pooled `AsyncQdrantClient`, `redis.asyncio.Redis`, and OpenAI-compatible `AsyncOpenAI` clients.
- **Ingestion Worker (`app.workers.ingestion_worker`):** Standalone consumer-group worker (`XREADGROUP` on `course:ingestion`) handling `lesson.upserted` and `course.deleted` events with `XAUTOCLAIM` recovery, dead-letter queue (`course:ingestion:dlq`), and a Redis liveness heartbeat (`rag:worker:heartbeat`).
- **Vector Store (`Qdrant`):** Stores lesson chunks in the `course_lessons` collection with keyword payload indexes on `courseId`, `lessonId`, and `language`.
- **Strict Retrieval & Graceful Fallbacks:** Searches strictly by `courseId` and requested `language` (two-tier `lessonId` + course-wide lookup, no fallback to `en`) and returns localized graceful responses if Redis/worker is offline, `courseId` is missing, or no chunks match.

---

## Project Layout

```text
rag-tutor-service/
├── app/
│   ├── api/
│   │   ├── dependencies.py         # Request ID correlation, provider getters, internal API key guard
│   │   └── routes/
│   │       ├── health.py           # GET /health (Qdrant, Redis, worker heartbeat)
│   │       ├── ingest.py           # POST /ingest, DELETE /courses/{course_id}
│   │       └── chat.py             # POST /chat
│   ├── config/
│   │   ├── logging.py              # structlog JSON logging with trace_id/course_id/lesson_id
│   │   └── settings.py             # Fail-fast pydantic-settings configuration
│   ├── core/
│   │   ├── chunker.py              # Heading- & code-block-aware tiktoken Markdown splitter
│   │   ├── clients.py              # Shared AsyncOpenAI client factory
│   │   ├── prompt_builder.py       # Grounded prompt formatting & localized fallback messages
│   │   ├── redis_checks.py         # Bounded Redis & worker heartbeat check
│   │   └── retriever.py            # Two-tier filtered Qdrant retriever
│   ├── providers/
│   │   ├── embeddings/             # EmbeddingProvider protocol + OpenAIEmbeddingProvider
│   │   ├── llm/                    # LLMProvider protocol + OpenAILLMProvider
│   │   └── vector_store/           # VectorStore protocol + QdrantVectorStore
│   ├── schemas/
│   │   ├── chat.py                 # ChatRequest, Citation, ChatResponse
│   │   └── course.py               # CoursePayload, ModulePayload, LessonPayload, IngestResponse
│   ├── services/
│   │   ├── ingestion_service.py    # Course & single-lesson indexing orchestration
│   │   └── tutor_pipeline.py       # Pre-checks, retrieval, prompting, and LLM response flow
│   ├── workers/
│   │   └── ingestion_worker.py     # Standalone Redis Streams worker
│   └── main.py                     # FastAPI app, lifespan client pooling, request middleware
├── fixtures/
│   └── sample_course.json          # Sample multilingual course fixture for local testing
├── tests/                          # Unit tests (pytest)
├── Dockerfile                      # Multi-stage Python 3.12 + uv production image
├── .dockerignore
├── docker-compose.yml              # Qdrant, Redis, ingestion worker, and FastAPI service
├── pyproject.toml
└── uv.lock
```

---

## Environment Configuration

Copy `.env.example` to `.env`:

```bash
cp .env.example .env
```

### Required Variables

| Variable | Description | Example |
| :--- | :--- | :--- |
| `LLM_BASE_URL` | OpenAI-compatible chat base URL | `https://api.openai.com/v1` |
| `LLM_API_KEY` | API key for the chat provider | `sk-...` |
| `CHAT_MODEL` | Chat completion model name | `gpt-4o-mini` |
| `EMBEDDING_MODEL` | Embedding model name | `text-embedding-3-small` |
| `QDRANT_URL` | Qdrant HTTP URL | `http://localhost:6333` |
| `REDIS_URL` | Redis connection URL | `redis://localhost:6379/0` |

### Optional Variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `EMBEDDING_BASE_URL` | `None` (uses `LLM_BASE_URL`) | Separate OpenAI-compatible base URL for embeddings |
| `EMBEDDING_API_KEY` | `None` (uses `LLM_API_KEY`) | Separate API key for embeddings |
| `EMBEDDING_DIMENSIONS` | `None` | Optional embedding vector size override & startup collection check |
| `QDRANT_COLLECTION_NAME` | `course_lessons` | Target Qdrant collection name |
| `INGESTION_STREAM_NAME` | `course:ingestion` | Redis Stream name for async ingestion events |
| `INGESTION_GROUP_NAME` | `rag-ingestion-workers` | Redis Streams consumer group name |
| `INGESTION_DLQ_STREAM_NAME` | `course:ingestion:dlq` | Dead-letter stream for malformed/failed events |
| `WORKER_HEARTBEAT_KEY` | `rag:worker:heartbeat` | Redis key updated by the worker for health/pre-checks |
| `WORKER_HEARTBEAT_TTL_SECONDS` | `15` | Heartbeat TTL in seconds |
| `WORKER_BLOCK_MS` | `5000` | `XREADGROUP` block timeout in milliseconds |
| `INTERNAL_API_KEY` | `None` | Shared secret for future `X-Internal-Api-Key` route enforcement |
| `APP_NAME` | `rag-tutor-service` | Service name in structured logs |
| `LOG_LEVEL` | `INFO` | Logging verbosity |

---

## Running with Docker Compose (Recommended)

From `rag-tutor-service/`, ensure `.env` is configured and run:

```bash
docker compose up -d --build
```

This builds `gencourse-rag-tutor:latest` and starts:
- **`gencourse-qdrant`** on `localhost:6333` (HTTP/UI) and `localhost:6334` (gRPC)
- **`gencourse-redis`** on `localhost:6379` (with AOF persistence)
- **`gencourse-rag-tutor-worker`** (`python -m app.workers.ingestion_worker`)
- **`gencourse-rag-tutor-api`** on `localhost:8000`

*(Note: `docker-compose.yml` overrides `QDRANT_URL` and `REDIS_URL` inside containers to `http://qdrant:6333` and `redis://redis:6379/0`, and maps `host.docker.internal` via `host-gateway`. If `LLM_BASE_URL` or `EMBEDDING_BASE_URL` points to a local service running on your host machine—such as Ollama—set it to `http://host.docker.internal:<port>/v1` in `.env` and ensure Ollama listens on `0.0.0.0` via `OLLAMA_HOST=0.0.0.0`.)*

---

## Running Locally (Development)

### Prerequisites
- Python 3.12+ and [`uv`](https://docs.astral.sh/uv/)
- Running Qdrant (`6333`) and Redis (`6379`) instances

### Setup & Run
```bash
cd rag-tutor-service
uv sync
```

Start the worker and API server in two terminals:
```bash
# Terminal 1: Ingestion worker
uv run python -m app.workers.ingestion_worker

# Terminal 2: FastAPI server
uv run uvicorn app.main:app --reload
```

---

## API & Stream Verification

### Health Check
```bash
curl -i http://localhost:8000/health
```

### Manual Course Ingestion (HTTP)
```bash
curl -i -X POST http://localhost:8000/ingest \
  -H "Content-Type: application/json" \
  --data-binary "@fixtures/sample_course.json"
```

### Async Lesson Ingestion via Redis Streams
```bash
redis-cli XADD course:ingestion '*' \
  event "lesson.upserted" \
  payload '{"courseId":"course_python_async_101","courseTitle":"Asynchronous Python & FastAPI Mastery","moduleId":"mod_asyncio_foundations","moduleTitle":"Asyncio Foundations","lesson":{"lessonId":"lesson_event_loop","title":"Understanding the Event Loop and Coroutines","order":1,"content":{"en":"## Cooperative Multitasking\n\nCoroutines yield control back to the event loop at await expressions."}}}'
```

### Chat Query
```bash
curl -i -X POST http://localhost:8000/chat \
  -H "Content-Type: application/json" \
  -H "X-Request-Id: chat-test-1" \
  -d '{
    "message": "How does cooperative multitasking work with await?",
    "courseId": "course_python_async_101",
    "lessonId": "lesson_event_loop",
    "language": "en",
    "history": []
  }'
```

### Delete Course Vectors
```bash
curl -i -X DELETE http://localhost:8000/courses/course_python_async_101
```

---

## Testing & Quality Checks

```bash
uv run pytest -v
uv run ruff check app tests
uv run pyright app tests
```
