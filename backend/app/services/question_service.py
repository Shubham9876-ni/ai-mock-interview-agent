"""Groq-backed grounded question generation and supported persistence."""

from __future__ import annotations

import logging

from pydantic import ValidationError
from sqlalchemy.orm import Session

from backend.app.core.config import Settings
from backend.app.models import InterviewQuestion as InterviewQuestionRecord
from backend.app.models import InterviewSession
from modules.document_ingestion import CandidateProfile, JobDescription, ResumeIngestion
from modules.question_generation import (
    GroundingError,
    InterviewQuestion,
    generate_interview_questions,
)

logger = logging.getLogger(__name__)


def _log_generation_failure(
    *,
    stage: str,
    error: Exception,
    resume: ResumeIngestion,
    job_description: JobDescription,
    generated_count: int | None = None,
    rejected_count: int | None = None,
    rejection_categories: dict[str, int] | None = None,
    provider_status: int | None = None,
) -> None:
    """Log counts and safe exception metadata without source-document contents."""
    resume_count = sum(bool(section.strip()) for section in resume.sections.values())
    jd_count = sum(
        len(items)
        for items in (
            job_description.required_skills,
            job_description.preferred_skills,
            job_description.qualifications,
            job_description.responsibilities,
        )
    )
    category_summary = ",".join(
        f"{name}:{count}"
        for name, count in sorted((rejection_categories or {}).items())
    ) or "none"
    logger.warning(
        "Question generation failed stage=%s exception_type=%s "
        "resume_evidence_items=%d jd_evidence_items=%d generated_questions=%s "
        "rejected_questions=%s rejection_categories=%s provider_status=%s",
        stage,
        type(error).__name__,
        resume_count,
        jd_count,
        generated_count if generated_count is not None else "unknown",
        rejected_count if rejected_count is not None else "unknown",
        category_summary,
        provider_status if provider_status is not None else "unknown",
    )


class QuestionProviderUnavailable(RuntimeError):
    """Raised when Groq credentials are not configured."""


class QuestionRateLimited(RuntimeError):
    """Raised when Groq asks the caller to retry later."""


class QuestionGenerationFailure(RuntimeError):
    """Raised when Groq fails or returns invalid/ungrounded structured output."""

    def __init__(
        self,
        message: str = "Question generation failed",
        *,
        failure_stage: str = "structured_output",
        provider_status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.failure_stage = failure_stage
        self.provider_status = provider_status


class InterviewSessionNotFound(ValueError):
    """Raised when a requested persistence target does not exist or match its JD."""


class InterviewQuestionsAlreadyExist(ValueError):
    """Raised rather than silently overwriting an existing generated question set."""


def generate_grounded_questions(
    resume: ResumeIngestion,
    profile: CandidateProfile,
    job_description: JobDescription,
    *,
    settings: Settings,
    max_questions: int,
) -> list[InterviewQuestion]:
    """Call the existing Groq generator and translate provider errors safely."""
    if settings.groq_api_key is None:
        _log_generation_failure(
            stage="provider_configuration",
            error=ValueError("Groq credentials are not configured"),
            resume=resume,
            job_description=job_description,
        )
        raise QuestionProviderUnavailable("Groq is not configured")

    from groq import APIError, Groq, RateLimitError

    try:
        client = Groq(
            api_key=settings.groq_api_key.get_secret_value(),
            base_url="https://api.groq.com",
        )
        return generate_interview_questions(
            resume,
            profile,
            job_description,
            client=client,
            model=settings.groq_model,
            max_questions=max_questions,
        )
    except RateLimitError as exc:
        _log_generation_failure(
            stage="provider_request",
            error=exc,
            resume=resume,
            job_description=job_description,
            provider_status=getattr(exc, "status_code", None),
        )
        raise QuestionRateLimited("Groq rate limit reached") from exc
    except APIError as exc:
        status_code = getattr(exc, "status_code", None)
        _log_generation_failure(
            stage="provider_request",
            error=exc,
            resume=resume,
            job_description=job_description,
            provider_status=status_code if isinstance(status_code, int) else None,
        )
        raise QuestionGenerationFailure(
            "Groq question generation failed",
            failure_stage="provider_request",
            provider_status=status_code if isinstance(status_code, int) else None,
        ) from exc
    except GroundingError as exc:
        _log_generation_failure(
            stage="grounding_validation",
            error=exc,
            resume=resume,
            job_description=job_description,
            generated_count=exc.generated_question_count,
            rejected_count=exc.rejected_question_count,
            rejection_categories=exc.rejection_categories,
        )
        raise QuestionGenerationFailure(
            "Generated question evidence did not pass grounding validation",
            failure_stage="grounding_validation",
        ) from exc
    except (ValidationError, ValueError, TypeError) as exc:
        _log_generation_failure(
            stage="structured_output",
            error=exc,
            resume=resume,
            job_description=job_description,
        )
        raise QuestionGenerationFailure(
            "Groq returned invalid structured question data",
            failure_stage="structured_output",
        ) from exc


def persist_generated_questions(
    session: Session,
    *,
    interview_id,
    parsed_jd: JobDescription,
    questions: list[InterviewQuestion],
) -> InterviewSession:
    """Persist generated questions using existing A3 columns only."""
    interview = session.get(InterviewSession, interview_id)
    if interview is None or interview.job_description != parsed_jd.raw_text:
        raise InterviewSessionNotFound("Interview was not found for this job description")

    interview.questions.extend(
        InterviewQuestionRecord(
            question_text=question.question_text,
            category=question.category.value,
            difficulty=question.difficulty,
            supporting_evidence=question.supporting_resume_evidence,
            question_order=index,
        )
        for index, question in enumerate(questions, start=1)
    )
    if not interview.target_role and parsed_jd.job_title:
        interview.target_role = parsed_jd.job_title
    session.commit()
    return interview


def validate_interview_target(session: Session, *, interview_id, parsed_jd: JobDescription) -> None:
    """Check a persistence target before making a paid provider request."""
    interview = session.get(InterviewSession, interview_id)
    if interview is None or interview.job_description != parsed_jd.raw_text:
        raise InterviewSessionNotFound("Interview was not found for this job description")
    if interview.questions:
        raise InterviewQuestionsAlreadyExist("Questions already exist for this interview")
