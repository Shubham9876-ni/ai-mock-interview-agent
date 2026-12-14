"""Interview management API schemas."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class InterviewCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_role: str | None = Field(default=None, max_length=200)
    job_description: str = Field(min_length=1, max_length=50_000)
    document_id: UUID | None = None


class InterviewStatusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str = Field(min_length=1, max_length=32)


class InterviewResponse(BaseModel):
    id: UUID
    user_id: UUID
    document_id: UUID | None
    job_description: str
    target_role: str | None
    status: str
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class InterviewQuestionResponse(BaseModel):
    id: UUID
    question_text: str
    category: str
    difficulty: str
    supporting_evidence: list[str]
    question_order: int


class InterviewQuestionListResponse(BaseModel):
    interview_id: UUID
    questions: list[InterviewQuestionResponse]


class LiveQuestionResponse(BaseModel):
    """Current persisted question or one of the two non-bank stage prompts."""

    id: UUID | None
    question_text: str
    category: str
    question_order: int | None


class LiveInterviewStateResponse(BaseModel):
    """Resumable live-interview progress returned to the authenticated owner."""

    interview_id: UUID
    status: str
    stage: str
    current_question: LiveQuestionResponse | None
    followup_count: int
    questions_asked: int
    total_questions: int
    started_at: datetime | None
    completed_at: datetime | None
