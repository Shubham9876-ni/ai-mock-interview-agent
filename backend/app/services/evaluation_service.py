"""Groq-backed, evidence-checked interview evaluation and report persistence."""

from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from statistics import mean

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.app.core.config import Settings
from backend.app.models import (
    EvaluationReport,
    InterviewAnswer,
    InterviewQuestion,
    InterviewSession,
)
from backend.app.services.document_service import load_stored_resume
from modules.document_ingestion import create_candidate_profile, parse_job_description

RUBRIC_VERSION = "a9-v2"
MAX_EVALUATION_COMPLETION_TOKENS = 16_384
# Groq checks the report against the schema only after the model has written
# it, and GPT-OSS sometimes leaves out a required field, adds one, or breaks
# the JSON. Such a response is requested once more before failing.
MAX_EVALUATION_ATTEMPTS = 2
_RETRYABLE_CATEGORIES = frozenset({"provider_structured_output_rejected", "invalid_structured_response"})
CRITERIA = (
    "relevance",
    "technical_accuracy",
    "clarity_and_structure",
    "specificity_and_examples",
    "communication_quality",
)
_FILLER_PATTERN = re.compile(r"\b(?:um+|uh+|erm+|er+)\b", re.IGNORECASE)
logger = logging.getLogger(__name__)


class CriterionScores(BaseModel):
    """Fixed five-criterion score set used consistently across interviews."""

    model_config = ConfigDict(extra="forbid")

    relevance: float = Field(ge=0, le=100)
    technical_accuracy: float = Field(ge=0, le=100)
    clarity_and_structure: float = Field(ge=0, le=100)
    specificity_and_examples: float = Field(ge=0, le=100)
    communication_quality: float = Field(ge=0, le=100)


class QuestionEvaluationDraft(BaseModel):
    """Validated feedback for one question and all its saved answer turns."""

    model_config = ConfigDict(extra="forbid")

    question_id: str = Field(min_length=36, max_length=36)
    criteria: CriterionScores
    explanation: str = Field(min_length=1, max_length=2000)
    strengths: list[str] = Field(max_length=8)
    improvement_areas: list[str] = Field(max_length=8)
    evidence_quotes: list[str] = Field(min_length=1, max_length=5)


class GroundedReportInsight(BaseModel):
    """Interview-level statement linked to one or more saved answers."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=1000)
    answer_ids: list[str] = Field(min_length=1)


class EvaluationDraft(BaseModel):
    """Validated qualitative report material returned by Groq."""

    model_config = ConfigDict(extra="forbid")

    answer_evaluations: list[QuestionEvaluationDraft] = Field(min_length=1)
    interview_summary: str = Field(min_length=1, max_length=3000)
    strengths: list[GroundedReportInsight] = Field(max_length=10)
    improvement_areas: list[GroundedReportInsight] = Field(max_length=10)
    recommendations: list[GroundedReportInsight] = Field(max_length=10)


class EvaluationProviderUnavailable(RuntimeError):
    """Raised when Groq credentials are missing."""


class EvaluationInputInvalid(RuntimeError):
    """Raised when there are no usable saved answers to evaluate."""


class EvaluationGenerationFailed(RuntimeError):
    """Raised when Groq fails or returns invalid or ungrounded evaluation data."""

    def __init__(
        self,
        message: str = "Interview evaluation could not be completed",
        *,
        stage: str = "response_validation",
        category: str = "invalid_structured_response",
    ) -> None:
        super().__init__(message)
        self.stage = stage
        self.category = category


class EvaluationPersistenceFailed(RuntimeError):
    """Raised when a validated evaluation report cannot be persisted."""


def _provider_error_details(exc: Exception) -> tuple[int | None, str | None, str]:
    """Extract safe status/code metadata and classify without logging provider text."""
    status = getattr(exc, "status_code", None)
    body = getattr(exc, "body", None)
    error = body.get("error", {}) if isinstance(body, dict) else {}
    if not isinstance(error, dict):
        error = {}
    code = error.get("code")
    code = code if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", code) else None
    message = error.get("message")
    message = message.casefold() if isinstance(message, str) else ""
    if "max_completion_tokens" in message and ("truncated" in message or "reached" in message):
        category = "completion_token_limit"
    elif code == "json_validate_failed":
        category = "provider_structured_output_rejected"
    else:
        category = "provider_request_failed"
    return status if isinstance(status, int) else None, code, category


def _log_evaluation_failure(
    *,
    stage: str,
    category: str,
    answer_count: int,
    generated_count: int = 0,
    rejected_count: int = 0,
    exception_class: str = "none",
    provider_status: int | None = None,
    provider_code: str | None = None,
    sqlstate: str | None = None,
) -> None:
    """Log diagnostic counts and exception metadata, never candidate/provider content."""
    logger.warning(
        "Interview evaluation failed stage=%s exception_class=%s provider_status=%s "
        "provider_code=%s sqlstate=%s answer_count=%d generated_count=%d "
        "rejected_count=%d rejection_category=%s",
        stage,
        exception_class,
        provider_status or "unavailable",
        provider_code or "unavailable",
        sqlstate or "unavailable",
        answer_count,
        generated_count,
        rejected_count,
        category,
    )


def _average(values: list[float]) -> float:
    """Return a one-decimal mean for the stable 0–100 evaluation rubric."""
    return round(mean(values), 1)


def _has_transcript_quote(quote: str, answer: str) -> bool:
    """Check a quote against transcript text while allowing whitespace variation."""
    normalize = lambda text: " ".join(text.split()).casefold()
    return bool(quote.strip()) and normalize(quote) in normalize(answer)


def _speech_analysis(answers: list[InterviewAnswer]) -> dict[str, object]:
    """Compute transcript-visible metrics and mark unavailable audio metrics clearly."""
    total_words = 0
    timed_words = 0
    timed_seconds = 0.0
    timed_answers = 0
    filler_count = 0

    for answer in answers:
        words = len(answer.answer_text.split())
        total_words += words
        filler_count += len(_FILLER_PATTERN.findall(answer.answer_text))
        if answer.answer_duration is not None and answer.answer_duration > 0:
            timed_words += words
            timed_seconds += answer.answer_duration
            timed_answers += 1

    if timed_seconds:
        wpm_value: float | None = round(timed_words / timed_seconds * 60, 1)
        wpm_status = "estimate"
        wpm_reason = (
            "Calculated from transcript word counts and saved total answer durations. "
            "The answer record does not identify whether an answer came from speech or typing."
        )
    else:
        wpm_value = None
        wpm_status = "unavailable"
        wpm_reason = "No positive answer durations were saved."

    return {
        "word_count": {"value": total_words, "status": "measured_from_saved_transcripts"},
        "words_per_minute": {
            "value": wpm_value,
            "status": wpm_status,
            "basis": "transcript words divided by saved answer duration",
            "timed_answer_count": timed_answers,
            "timed_word_count": timed_words,
            "duration_seconds": round(timed_seconds, 1),
            "reason": wpm_reason,
        },
        "filler_words": {
            "count": filler_count,
            "per_100_words": round(filler_count / total_words * 100, 1) if total_words else 0.0,
            "terms_counted": ["um", "uh", "erm", "er"],
            "status": "measured_from_saved_transcript_text",
            "caveat": "Counts only tokens present in the stored transcript; transcription may omit disfluencies.",
        },
        "long_pauses": {
            "count": None,
            "status": "unavailable",
            "reason": "Saved answers have no word-level or pause timestamps.",
        },
        "speaking_patterns": {
            "assessment": None,
            "status": "unavailable",
            "reason": "Audio and word-level timing data are not persisted for these answers.",
        },
    }


def _build_category_scores(
    questions: list[InterviewQuestion],
    answer_evaluations: list[dict[str, object]],
) -> list[dict[str, object]]:
    """Aggregate category scores once per evaluated main question."""
    evaluation_by_id = {item["question_id"]: item for item in answer_evaluations}
    groups: dict[str, list[dict[str, object]]] = defaultdict(list)
    for question in questions:
        evaluation = evaluation_by_id[str(question.id)]
        groups[question.category].append(evaluation)

    result: list[dict[str, object]] = []
    for category, evaluations in groups.items():
        criteria = {
            name: _average([item["criterion_scores"][name] for item in evaluations])
            for name in CRITERIA
        }
        result.append(
            {
                "category": category,
                "score": _average([item["score"] for item in evaluations]),
                "question_count": len(evaluations),
                "criterion_scores": criteria,
            }
        )
    return result



def _request_evaluation(
    client, settings: Settings, messages: list[dict[str, str]], *, answer_count: int
) -> EvaluationDraft:
    """Ask Groq for one report and parse it; failures are logged without content."""
    try:
        response = client.chat.completions.create(
            model=settings.groq_model,
            messages=messages,
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": "interview_evaluation",
                    "strict": True,
                    "schema": EvaluationDraft.model_json_schema(),
                },
            },
            # Groq defaults to a short completion budget. GPT-OSS uses part of that
            # budget for reasoning, so detailed multi-answer JSON reports can otherwise
            # be cut off before required fields are emitted.
            max_completion_tokens=MAX_EVALUATION_COMPLETION_TOKENS,
            reasoning_effort="low",
        )
    except Exception as exc:  # Provider/network exceptions must not leak details to clients.
        status, code, category = _provider_error_details(exc)
        _log_evaluation_failure(
            stage="provider_request",
            category=category,
            answer_count=answer_count,
            exception_class=type(exc).__name__,
            provider_status=status,
            provider_code=code,
        )
        raise EvaluationGenerationFailed(stage="provider_request", category=category) from exc

    try:
        content = response.choices[0].message.content if response.choices else None
        if not content:
            _log_evaluation_failure(
                stage="response_parsing",
                category="empty_provider_response",
                answer_count=answer_count,
            )
            raise EvaluationGenerationFailed(
                stage="response_parsing", category="empty_provider_response"
            )
        return EvaluationDraft.model_validate_json(content)
    except EvaluationGenerationFailed:
        raise
    except (ValidationError, ValueError, TypeError, IndexError, AttributeError) as exc:
        _log_evaluation_failure(
            stage="response_parsing",
            category="invalid_structured_response",
            answer_count=answer_count,
            exception_class=type(exc).__name__,
        )
        raise EvaluationGenerationFailed(
            stage="response_parsing", category="invalid_structured_response"
        ) from exc

def evaluate_completed_interview(
    session: Session, *, interview: InterviewSession, settings: Settings
) -> EvaluationReport:
    """Evaluate saved answers, verify transcript evidence, then persist one report."""
    # Serialize evaluation requests for the same interview on PostgreSQL. This prevents
    # duplicate Groq calls and duplicate report rows for repeated/concurrent requests.
    locked_interview = session.scalar(
        select(InterviewSession)
        .where(InterviewSession.id == interview.id)
        .with_for_update()
    )
    if locked_interview is None:
        raise EvaluationInputInvalid("Interview is unavailable")

    report = session.scalar(
        select(EvaluationReport).where(EvaluationReport.interview_id == locked_interview.id)
    )
    if report is not None and report.evaluation_data.get("rubric_version") == RUBRIC_VERSION:
        return report

    answers = session.scalars(
        select(InterviewAnswer)
        .where(InterviewAnswer.interview_id == locked_interview.id)
        .order_by(InterviewAnswer.created_at, InterviewAnswer.id)
    ).all()
    if not answers or any(not answer.answer_text.strip() for answer in answers):
        raise EvaluationInputInvalid("No non-empty saved answers are available to evaluate")

    if settings.groq_api_key is None or not settings.groq_api_key.get_secret_value().strip():
        raise EvaluationProviderUnavailable

    if any(answer.question.interview_id != locked_interview.id for answer in answers):
        _log_evaluation_failure(
            stage="input_validation",
            category="answer_question_interview_mismatch",
            answer_count=len(answers),
            rejected_count=1,
        )
        raise EvaluationInputInvalid("Saved answers are not associated with this interview")

    answers_by_question: dict[str, list[InterviewAnswer]] = defaultdict(list)
    questions_by_id: dict[str, InterviewQuestion] = {}
    for answer in answers:
        question_id = str(answer.question_id)
        answers_by_question[question_id].append(answer)
        questions_by_id[question_id] = answer.question
    question_ids = list(answers_by_question)
    questions = [questions_by_id[question_id] for question_id in question_ids]
    source = [
        {
            "question_id": question_id,
            "question": questions_by_id[question_id].question_text,
            "question_category": questions_by_id[question_id].category,
            "resume_evidence_on_saved_question": questions_by_id[question_id].supporting_evidence or [],
            "answer_segments": [
                {
                    "answer_id": str(answer.id),
                    "answer_stage": answer.answer_stage,
                    "created_at": answer.created_at.isoformat() if answer.created_at else None,
                    "saved_candidate_transcript": answer.answer_text,
                }
                for answer in answers_by_question[question_id]
            ],
        }
        for question_id in question_ids
    ]

    system_prompt = (
        "You are an interview-practice coach. Evaluate only the saved questions and candidate "
        "transcript segments in the input. Evaluate each original question exactly once using all "
        "its chronological answer segments, including clarification and follow-up turns. Never "
        "combine segments from different question IDs. Never invent candidate facts or treat job requirements as "
        "candidate experience. Resume evidence is context for the question, not proof that the "
        "candidate said something in an answer. For each question, provide one or more exact, "
        "verbatim evidence_quotes copied from an individual saved_candidate_transcript segment "
        "for that question; never paraphrase or join fragments into a quote. "
        "Score each criterion from 0 to 100 using the same rubric: relevance measures how directly "
        "the answer addresses the question; technical_accuracy measures correctness where the "
        "question requires it and otherwise factual consistency; clarity_and_structure measures "
        "logical organization; specificity_and_examples measures concrete details/examples actually "
        "given; communication_quality measures understandable, focused expression. Use these "
        "anchors consistently: 90–100 exceptional and complete, 75–89 strong with small gaps, "
        "60–74 adequate but incomplete, 40–59 limited or unclear, 0–39 absent or substantially "
        "incorrect. Be constructive and specific. Link every interview-level strength, improvement, "
        "and recommendation to one or more supplied answer IDs. Recommendations must be practical "
        "learning actions. Do not make hiring, rejection, or employability decisions. "
        "Keep the report concise so it can be returned completely: at most three sentences per "
        "explanation; at most three strengths and three improvement areas per question, each one "
        "short sentence; at most three interview-level strengths, improvement areas, and "
        "recommendations. Return only one JSON object matching the requested schema. It must "
        "include every required field: answer_evaluations (one item per question, each with "
        "question_id, criteria, explanation, strengths, improvement_areas, evidence_quotes), "
        "interview_summary, strengths, improvement_areas, and recommendations (each insight with "
        "text and answer_ids). Do not add any other fields."
    )

    from groq import Groq

    client = Groq(
        api_key=settings.groq_api_key.get_secret_value(),
        # The Groq SDK adds /openai/v1 to this origin for resource requests.
        base_url="https://api.groq.com",
        timeout=30.0,
    )
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps(source, ensure_ascii=False)},
    ]
    evaluation: EvaluationDraft | None = None
    for attempt in range(1, MAX_EVALUATION_ATTEMPTS + 1):
        try:
            evaluation = _request_evaluation(client, settings, messages, answer_count=len(answers))
            break
        except EvaluationGenerationFailed as exc:
            if attempt == MAX_EVALUATION_ATTEMPTS or exc.category not in _RETRYABLE_CATEGORIES:
                raise
            logger.info(
                "Interview evaluation retrying after rejected structure attempt=%d category=%s",
                attempt,
                exc.category,
            )
    assert evaluation is not None

    answers_by_id = {str(answer.id): answer for answer in answers}
    actual_ids = [item.question_id for item in evaluation.answer_evaluations]
    expected_ids = set(questions_by_id)
    if set(actual_ids) != expected_ids or len(actual_ids) != len(expected_ids):
        _log_evaluation_failure(
            stage="response_validation",
            category="question_set_mismatch",
            answer_count=len(answers),
            generated_count=len(actual_ids),
            rejected_count=max(
                1,
                abs(len(expected_ids) - len(actual_ids)),
                len(set(actual_ids) - expected_ids),
            ),
        )
        raise EvaluationGenerationFailed(
            "Provider returned an incomplete question set",
            stage="response_validation",
            category="answer_set_mismatch",
        )

    answer_payloads: list[dict[str, object]] = []
    evidence_rejections = 0
    for item in evaluation.answer_evaluations:
        question_answers = answers_by_question[item.question_id]
        evidence_sources: list[dict[str, str]] = []
        for quote in item.evidence_quotes:
            source_answer = next(
                (
                    answer
                    for answer in question_answers
                    if _has_transcript_quote(quote, answer.answer_text)
                ),
                None,
            )
            if source_answer is None:
                evidence_rejections += 1
                continue
            evidence_sources.append({"answer_id": str(source_answer.id), "quote": quote})
        if not evidence_sources:
            evidence_rejections += 1
            continue
        criterion_scores = item.criteria.model_dump(mode="json")
        score = _average([criterion_scores[name] for name in CRITERIA])
        question = questions_by_id[item.question_id]
        answer_payloads.append(
            {
                "question_id": str(question.id),
                "answer_ids": [str(answer.id) for answer in question_answers],
                "question_text": question.question_text,
                "category": question.category,
                "answer_stage": question_answers[0].answer_stage,
                "score": score,
                "criterion_scores": criterion_scores,
                "feedback": item.explanation,
                "explanation": item.explanation,
                "strengths": item.strengths,
                "improvement_areas": item.improvement_areas,
                "evidence_quotes": item.evidence_quotes,
                "evidence_sources": evidence_sources,
            }
        )
    if evidence_rejections:
        _log_evaluation_failure(
            stage="evidence_validation",
            category="transcript_quote_mismatch",
            answer_count=len(answers),
            generated_count=len(actual_ids),
            rejected_count=evidence_rejections,
        )
        raise EvaluationGenerationFailed(
            "Provider evidence did not match a saved transcript",
            stage="evidence_validation",
            category="transcript_quote_mismatch",
        )

    expected_id_list = set(answers_by_id)
    all_insights = (
        evaluation.strengths + evaluation.improvement_areas + evaluation.recommendations
    )
    if any(
        not insight.answer_ids or not set(insight.answer_ids).issubset(expected_id_list)
        for insight in all_insights
    ):
        _log_evaluation_failure(
            stage="evidence_validation",
            category="invalid_answer_reference",
            answer_count=len(answers),
            generated_count=len(actual_ids),
            rejected_count=1,
        )
        raise EvaluationGenerationFailed(
            "Provider returned an invalid answer reference",
            stage="evidence_validation",
            category="invalid_answer_reference",
        )

    category_scores = _build_category_scores(questions, answer_payloads)
    overall_score = _average([item["score"] for item in answer_payloads])
    resume_profile = None
    document = locked_interview.document
    if (
        document is not None
        and document.user_id == locked_interview.user_id
        and document.document_type == "resume"
    ):
        resume = load_stored_resume(document)
        if resume is not None:
            resume_profile = create_candidate_profile(
                resume, parse_job_description(locked_interview.job_description)
            )
    account_name = locked_interview.user.name.strip() if locked_interview.user.name else ""
    if account_name.casefold() in {
        "nil",
        "null",
        "none",
        "unknown",
        "not available",
        "not specified",
    }:
        account_name = ""
    candidate_name = (resume_profile.candidate_name if resume_profile else None) or account_name or None
    parsed_role = parse_job_description(locked_interview.job_description).job_title
    target_role = locked_interview.target_role or parsed_role
    report_data: dict[str, object] = {
        "rubric_version": RUBRIC_VERSION,
        "rubric": {
            "criteria": list(CRITERIA),
            "answer_score": "arithmetic mean of the five criterion scores",
            "overall_score": "arithmetic mean of question scores; questions are weighted equally",
            "category_score": "arithmetic mean of question scores in the category",
        },
        "candidate": {"name": candidate_name},
        "interview": {
            "id": str(locked_interview.id),
            "target_role": target_role,
            "status": locked_interview.interview_status,
            "interview_date": locked_interview.created_at.isoformat()
            if locked_interview.created_at
            else None,
            "started_at": locked_interview.started_at.isoformat()
            if locked_interview.started_at
            else None,
            "completed_at": locked_interview.completed_at.isoformat()
            if locked_interview.completed_at
            else None,
            "question_count": len(locked_interview.questions),
            "evaluated_question_count": len(answer_payloads),
            "answer_count": len(answers),
        },
        "interview_summary": evaluation.interview_summary,
        "category_scores": category_scores,
        "answer_evaluations": answer_payloads,
        "strength_evidence": [item.model_dump(mode="json") for item in evaluation.strengths],
        "improvement_evidence": [
            item.model_dump(mode="json") for item in evaluation.improvement_areas
        ],
        "recommendations": [item.model_dump(mode="json") for item in evaluation.recommendations],
        "speech_analysis": _speech_analysis(answers),
        "decision_scope": "Practice feedback only; this report does not make hiring decisions.",
    }

    if report is None:
        report = EvaluationReport(interview_id=locked_interview.id)
        session.add(report)
    report.overall_score = overall_score
    report.evaluation_data = report_data
    report.strengths = [item.text for item in evaluation.strengths]
    report.improvement_areas = [item.text for item in evaluation.improvement_areas]
    try:
        session.commit()
        session.refresh(report)
    except SQLAlchemyError as exc:
        session.rollback()
        driver_exception = getattr(exc, "orig", None)
        sqlstate = (
            getattr(driver_exception, "sqlstate", None)
            or getattr(driver_exception, "pgcode", None)
            or getattr(exc, "sqlstate", None)
            or getattr(exc, "pgcode", None)
        )
        _log_evaluation_failure(
            stage="report_persistence",
            category="database_write_failed",
            answer_count=len(answers),
            generated_count=len(answer_payloads),
            exception_class=type(exc).__name__,
            sqlstate=sqlstate,
        )
        raise EvaluationPersistenceFailed from exc
    return report
