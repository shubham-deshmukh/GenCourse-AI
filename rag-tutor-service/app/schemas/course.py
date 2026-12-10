from pydantic import BaseModel, ConfigDict, Field


class LessonPayload(BaseModel):
    """Lesson content pushed from gencourse-backend (or dummy fixture)."""

    model_config = ConfigDict(populate_by_name=True)

    lesson_id: str = Field(..., alias="lessonId", min_length=1)
    title: str = Field(..., min_length=1)
    order: int = 0
    objectives: list[str] = Field(default_factory=list)
    content: dict[str, str] = Field(default_factory=dict)
    script: str | None = None


class ModulePayload(BaseModel):
    """Module grouping lessons inside a course."""

    model_config = ConfigDict(populate_by_name=True)

    module_id: str = Field(..., alias="moduleId", min_length=1)
    title: str = Field(..., min_length=1)
    order: int = 0
    lessons: list[LessonPayload] = Field(default_factory=list)


class CoursePayload(BaseModel):
    """Full course payload pushed to rag-tutor-service for indexing."""

    model_config = ConfigDict(populate_by_name=True)

    course_id: str = Field(..., alias="courseId", min_length=1)
    title: str = Field(..., min_length=1)
    description: str = ""
    modules: list[ModulePayload] = Field(default_factory=list)


class IngestResponse(BaseModel):
    """Summary returned after indexing a course into the vector store."""

    course_id: str
    chunks_indexed: int
    lessons_processed: int
    languages: list[str]
