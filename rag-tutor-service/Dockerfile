# Stage 1: Install locked production dependencies with uv
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS builder

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project


# Stage 2: Minimal Python runtime image
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH" \
    TIKTOKEN_CACHE_DIR=/app/.tiktoken_cache

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Create non-root user for runtime execution
RUN groupadd --system appgroup && useradd --system --gid appgroup --create-home appuser

# Copy pre-built virtualenv from builder
COPY --from=builder /app/.venv /app/.venv

# Pre-warm tiktoken cl100k_base BPE cache so runtime requires no external download
RUN python -c "import tiktoken; tiktoken.get_encoding('cl100k_base')" \
    && chown -R appuser:appgroup /app

COPY --chown=appuser:appgroup app ./app
COPY --chown=appuser:appgroup fixtures ./fixtures

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
