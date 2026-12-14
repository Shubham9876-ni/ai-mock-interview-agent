"""Request and response schemas for resume processing."""

from __future__ import annotations

from uuid import UUID

from modules.document_ingestion import CandidateProfile, JobDescription, ResumeIngestion
from pydantic import BaseModel, ConfigDict, Field, model_validator


class ResumeProcessingResponse(BaseModel):
    """Processed resume data and safe upload metadata."""

    model_config = ConfigDict(extra="forbid")

    document_id: UUID | None = None
    original_filename: str
    file_type: str
    resume: ResumeIngestion


class InterviewPreparationRequest(BaseModel):
    """Resume and job-description input used to prepare an interview."""

    model_config = ConfigDict(extra="forbid")

    resume: ResumeIngestion
    job_description: str = Field(min_length=1, max_length=50_000)
    document_id: UUID | None = None

    @model_validator(mode="after")
    def validate_resume_text(self) -> InterviewPreparationRequest:
        """Bound client-supplied extracted text before it reaches the AI service."""
        if len(self.resume.raw_text) > 2_000_000:
            raise ValueError("Resume text exceeds the 2 MB processing limit")
        return self


class CandidateProfileResponse(BaseModel):
    """Parsed job requirements and profile derived from actual resume content."""

    resume: ResumeIngestion
    job_description: JobDescription
    candidate_profile: CandidateProfile
    ingestion_summary: str
    interview_id: UUID | None = None
