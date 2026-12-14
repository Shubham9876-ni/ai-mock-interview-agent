"""Prepare candidate and job-description data using Phase 2 parsing functions."""

from __future__ import annotations

from backend.app.models import Document, InterviewSession, User
from modules.document_ingestion import (
    CandidateProfile,
    JobDescription,
    ResumeIngestion,
    create_candidate_profile,
    format_ingestion_summary,
    parse_job_description,
)
from sqlalchemy.orm import Session


class InterviewOwnerNotFound(ValueError):
    """Raised when a requested persisted interview owner does not exist."""


class InterviewDocumentNotFound(ValueError):
    """Raised when a document is missing or does not belong to the supplied user."""


def prepare_interview_data(
    resume: ResumeIngestion, job_description_text: str
) -> tuple[JobDescription, CandidateProfile, str]:
    """Parse the JD and derive a candidate profile without inferring missing facts."""
    parsed_jd = parse_job_description(job_description_text)
    profile = create_candidate_profile(resume, parsed_jd)
    return parsed_jd, profile, format_ingestion_summary(profile, resume)


def persist_interview_session(
    session: Session,
    *,
    user_id,
    document_id,
    parsed_jd: JobDescription,
    profile: CandidateProfile,
) -> InterviewSession:
    """Persist a prepared interview only for an existing owner in the A3 schema."""
    if session.get(User, user_id) is None:
        raise InterviewOwnerNotFound("User was not found")
    if document_id is not None:
        document = session.get(Document, document_id)
        if document is None or document.user_id != user_id:
            raise InterviewDocumentNotFound("Document was not found for this user")

    interview = InterviewSession(
        user_id=user_id,
        document_id=document_id,
        job_description=parsed_jd.raw_text,
        target_role=profile.target_role,
    )
    session.add(interview)
    session.commit()
    session.refresh(interview)
    return interview
