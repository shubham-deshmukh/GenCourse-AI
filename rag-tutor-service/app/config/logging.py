import logging
import sys
from typing import Any

import structlog


def configure_logging(log_level: str = "INFO") -> None:
    """Configure structlog JSON logging with contextvars support."""
    numeric_level = getattr(logging, log_level.upper(), logging.INFO)

    shared_processors: list[structlog.types.Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]

    structlog.configure(
        processors=[
            *shared_processors,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared_processors,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.JSONRenderer(),
        ],
    )

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
    root_logger.setLevel(numeric_level)

    for logger_name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uvicorn_logger = logging.getLogger(logger_name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    """Return a structlog logger bound with the given module/component name."""
    return structlog.get_logger(name)


def bind_log_context(
    *,
    trace_id: str | None = None,
    course_id: str | None = None,
    lesson_id: str | None = None,
    **extra: Any,
) -> None:
    """Bind standard RAG tutor correlation fields to async contextvars."""
    context: dict[str, Any] = {}
    if trace_id is not None:
        context["trace_id"] = trace_id
    if course_id is not None:
        context["course_id"] = course_id
    if lesson_id is not None:
        context["lesson_id"] = lesson_id
    context.update({k: v for k, v in extra.items() if v is not None})
    if context:
        structlog.contextvars.bind_contextvars(**context)


def clear_log_context() -> None:
    """Clear bound structlog contextvars for the current execution context."""
    structlog.contextvars.clear_contextvars()
