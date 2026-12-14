"""Schemas for persisting interview answers and returning evaluations."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class InterviewAnswerCreate(BaseModel):
    """A transcript or typed answer linked to a saved interview question."""

    model_config = ConfigDict(extra="forbid")

    question_id: UUID
    answer_text: str = Field(min_length=1, max_length=20_000)
    answer_duration: float | None = Field(default=None, ge=0, le=7200)

    @field_validator("answer_text")
    @classmethod
    def require_nonblank_answer(cls, value: str) -> str:
        """Reject whitespace-only answers and store trimmed text."""
        value = value.strip()
        if not value:
            raise ValueError("Answer text must not be blank")
        return value


class InterviewAnswerResponse(BaseModel):
    """Persisted answer with its source question identifier."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    interview_id: UUID
    question_id: UUID
    answer_text: str
    answer_stage: str = "introduction"
    answer_duration: float | None
    created_at: datetime


class InterviewEvaluationResponse(BaseModel):
    """Structured persisted feedback from one completed mock interview."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    interview_id: UUID
    overall_score: float | None
    evaluation_data: dict[str, object]
    strengths: list[str]
    improvement_areas: list[str]
    created_at: datetime
