"""Question-generation API schemas."""

from __future__ import annotations

from uuid import UUID

from modules.document_ingestion import CandidateProfile, ResumeIngestion
from modules.question_generation import InterviewQuestion
from pydantic import BaseModel, ConfigDict, Field, model_validator


class QuestionGenerationRequest(BaseModel):
    """Resume and JD sources for grounded question generation."""

    model_config = ConfigDict(extra="forbid")

    resume: ResumeIngestion
    job_description: str = Field(min_length=1, max_length=50_000)
    interview_id: UUID | None = None
    max_questions: int = Field(default=10, ge=1, le=12)

    @model_validator(mode="after")
    def validate_resume_text(self) -> QuestionGenerationRequest:
        """Bound client-supplied resume content before invoking the provider."""
        if len(self.resume.raw_text) > 2_000_000:
            raise ValueError("Resume text exceeds the 2 MB processing limit")
        return self


class GeneratedQuestionResponse(BaseModel):
    """Validated question set with evidence provenance."""

    candidate_profile: CandidateProfile
    questions: list[InterviewQuestion]
    interview_id: UUID | None = None


class ErrorResponse(BaseModel):
    """Safe API error response."""

    detail: str
