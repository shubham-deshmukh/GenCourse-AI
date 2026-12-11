from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ChatHistoryMessage(BaseModel):
    """Single historical turn supplied by the caller."""

    role: Literal["user", "assistant"]
    content: str = Field(..., min_length=1)


class ChatRequest(BaseModel):
    """Incoming payload for POST /chat."""

    model_config = ConfigDict(populate_by_name=True)

    message: str = Field(..., min_length=1)
    course_id: str | None = Field(default=None, alias="courseId")
    lesson_id: str | None = Field(default=None, alias="lessonId")
    language: str = Field(default="en", min_length=2, max_length=10)
    history: list[ChatHistoryMessage] = Field(default_factory=list)

    @field_validator("message")
    @classmethod
    def _validate_non_blank_message(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("message must not be blank")
        return cleaned


class Citation(BaseModel):
    """Source chunk metadata returned alongside a grounded tutor response."""

    model_config = ConfigDict(populate_by_name=True, serialize_by_alias=True)

    course_id: str = Field(..., alias="courseId")
    module_id: str = Field(..., alias="moduleId")
    module_title: str = Field(..., alias="moduleTitle")
    lesson_id: str = Field(..., alias="lessonId")
    lesson_title: str = Field(..., alias="lessonTitle")
    chunk_index: int = Field(..., alias="chunkIndex")
    score: float


class ChatResponse(BaseModel):
    """Response returned by POST /chat."""

    model_config = ConfigDict(populate_by_name=True, serialize_by_alias=True)

    response: str
    citations: list[Citation] = Field(default_factory=list)
    trace_id: str = Field(..., alias="traceId")
