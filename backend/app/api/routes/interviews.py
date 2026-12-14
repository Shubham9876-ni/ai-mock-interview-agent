"""Interview preparation, question generation, and session management endpoints."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.auth.dependencies import get_current_user
from backend.app.db.session import get_db
from backend.app.interview.engine import (
    LiveInterviewClosed,
    LiveInterviewNotFound,
    end_interview,
    get_live_state,
    next_question,
)
from backend.app.models import (
    Document,
    EvaluationReport,
    InterviewAnswer,
    InterviewQuestion,
    InterviewSession,
    User,
)
from backend.app.schemas.documents import (
    CandidateProfileResponse,
    InterviewPreparationRequest,
)
from backend.app.schemas.interview_results import (
    InterviewAnswerCreate,
    InterviewAnswerResponse,
    InterviewEvaluationResponse,
)
from backend.app.schemas.interviews import (
    InterviewCreateRequest,
    InterviewQuestionListResponse,
    InterviewQuestionResponse,
    InterviewResponse,
    InterviewStatusRequest,
    LiveInterviewStateResponse,
)
from backend.app.schemas.questions import (
    GeneratedQuestionResponse,
    QuestionGenerationRequest,
)
from backend.app.services.document_service import load_stored_resume
from backend.app.services.evaluation_service import (
    EvaluationGenerationFailed,
    EvaluationInputInvalid,
    EvaluationPersistenceFailed,
    EvaluationProviderUnavailable,
    evaluate_completed_interview,
)
from backend.app.services.interview_preparation_service import (
    InterviewDocumentNotFound,
    InterviewOwnerNotFound,
    persist_interview_session,
    prepare_interview_data,
)
from backend.app.services.question_service import (
    InterviewQuestionsAlreadyExist,
    InterviewSessionNotFound,
    QuestionGenerationFailure,
    QuestionProviderUnavailable,
    QuestionRateLimited,
    generate_grounded_questions,
    persist_generated_questions,
    validate_interview_target,
)
from backend.app.vision.session_service import stop_for_interview
from modules.document_ingestion import parse_job_description

router = APIRouter(prefix="/interviews", tags=["interviews"])


def _live_response(state) -> LiveInterviewStateResponse:
    return LiveInterviewStateResponse(
        interview_id=state.interview_id,
        status=state.status,
        stage=state.stage,
        current_question=(
            {
                "id": state.current_question.id,
                "question_text": state.current_question.question_text,
                "category": state.current_question.category,
                "question_order": state.current_question.question_order,
            }
            if state.current_question is not None
            else None
        ),
        followup_count=state.followup_count,
        questions_asked=state.questions_asked,
        total_questions=state.total_questions,
        started_at=state.started_at,
        completed_at=state.completed_at,
    )

ALLOWED_TRANSITIONS = {
    "created": {"in_progress", "cancelled"},
    "in_progress": {"completed", "cancelled"},
    "completed": set(),
    "cancelled": set(),
}


def _interview_response(interview: InterviewSession) -> InterviewResponse:
    target_role = interview.target_role or parse_job_description(interview.job_description).job_title
    return InterviewResponse(
        id=interview.id,
        user_id=interview.user_id,
        document_id=interview.document_id,
        job_description=interview.job_description,
        target_role=target_role,
        status=interview.interview_status,
        started_at=interview.started_at,
        completed_at=interview.completed_at,
        created_at=interview.created_at,
        updated_at=interview.updated_at,
    )


def _owned_interview(session: Session, interview_id: UUID, user: User) -> InterviewSession:
    interview = session.get(InterviewSession, interview_id)
    if interview is None or interview.user_id != user.id:
        raise HTTPException(status_code=404, detail="Interview was not found")
    return interview


def _owned_document(session: Session, document_id: UUID | None, user: User) -> None:
    if document_id is None:
        return
    document = session.get(Document, document_id)
    if document is None or document.user_id != user.id:
        raise HTTPException(status_code=404, detail="Document was not found for this user")


@router.post("/prepare", response_model=CandidateProfileResponse)
def prepare_interview(
    request: InterviewPreparationRequest,
    session: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> CandidateProfileResponse:
    """Prepare a profile and create an owned interview session."""
    try:
        parsed_jd, profile, summary = prepare_interview_data(
            request.resume, request.job_description
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    _owned_document(session, request.document_id, current_user)
    try:
        interview = persist_interview_session(
            session,
            user_id=current_user.id,
            document_id=request.document_id,
            parsed_jd=parsed_jd,
            profile=profile,
        )
    except (InterviewOwnerNotFound, InterviewDocumentNotFound) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    return CandidateProfileResponse(
        resume=request.resume,
        job_description=parsed_jd,
        candidate_profile=profile,
        ingestion_summary=summary,
        interview_id=interview.id,
    )


@router.get("/{interview_id}/preparation", response_model=CandidateProfileResponse)
def read_interview_preparation(
    interview_id: UUID,
    session: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> CandidateProfileResponse:
    """Rebuild an owned resume profile and parsed JD after a page refresh."""
    interview = _owned_interview(session, interview_id, current_user)
    if interview.document_id is None:
        raise HTTPException(status_code=404, detail="No resume is attached to this interview")
    document = session.get(Document, interview.document_id)
    if (
        document is None
        or document.user_id != current_user.id
        or document.document_type != "resume"
    ):
        raise HTTPException(status_code=404, detail="Resume was not found for this interview")

    resume = load_stored_resume(document)
    if resume is None:
        raise HTTPException(
            status_code=410,
            detail="The stored resume is unavailable; upload it again to retry preparation.",
        )
    try:
        parsed_jd, profile, summary = prepare_interview_data(
            resume, interview.job_description
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Saved interview preparation data is invalid") from exc

    return CandidateProfileResponse(
        resume=resume,
        job_description=parsed_jd,
        candidate_profile=profile,
        ingestion_summary=summary,
        interview_id=interview.id,
    )


@router.post("/generate-questions", response_model=GeneratedQuestionResponse)
def generate_questions(
    http_request: Request,
    request: QuestionGenerationRequest,
    session: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> GeneratedQuestionResponse:
    """Generate grounded questions only for an interview owned by the current user."""
    resume = request.resume
    if request.interview_id is not None:
        interview = _owned_interview(session, request.interview_id, current_user)
        if interview.document_id is not None:
            document = session.get(Document, interview.document_id)
            if (
                document is None
                or document.user_id != current_user.id
                or document.document_type != "resume"
            ):
                raise HTTPException(status_code=404, detail="Resume was not found for this interview")
            resume = load_stored_resume(document)
            if resume is None:
                raise HTTPException(
                    status_code=410,
                    detail="The stored resume is unavailable; upload it again to retry preparation.",
                )
    try:
        parsed_jd, profile, _summary = prepare_interview_data(
            resume, request.job_description
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if request.interview_id is not None:
        try:
            validate_interview_target(
                session, interview_id=request.interview_id, parsed_jd=parsed_jd
            )
        except InterviewQuestionsAlreadyExist as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except InterviewSessionNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    try:
        questions = generate_grounded_questions(
            resume,
            profile,
            parsed_jd,
            settings=http_request.app.state.settings,
            max_questions=request.max_questions,
        )
    except QuestionRateLimited as exc:
        raise HTTPException(status_code=429, detail="Question provider rate limit reached") from exc
    except QuestionProviderUnavailable as exc:
        raise HTTPException(status_code=503, detail="Question provider is unavailable") from exc
    except QuestionGenerationFailure as exc:
        saved_note = (
            "Your interview session is saved. " if request.interview_id is not None else ""
        )
        if exc.failure_stage == "provider_request":
            if exc.provider_status == 413:
                detail = (
                    "The resume and job description are too large for question generation. "
                    f"{saved_note}Shorten the source documents and retry."
                )
            elif exc.provider_status is not None and 400 <= exc.provider_status < 500:
                detail = (
                    f"The question provider rejected the request (HTTP {exc.provider_status}). "
                    f"{saved_note}Check provider configuration or retry."
                )
            else:
                detail = (
                    "The question provider could not complete the request. "
                    f"{saved_note}You can safely retry."
                )
        elif exc.failure_stage == "grounding_validation":
            detail = (
                "Generated questions did not pass resume and job-description evidence checks. "
                f"{saved_note}No questions were saved. Review the extracted resume and JD context, "
                "then safely retry."
            )
        else:
            detail = (
                "The question provider returned an incomplete or invalid response. "
                f"{saved_note}No questions were saved; you can safely retry."
            )
        raise HTTPException(status_code=502, detail=detail) from exc

    if request.interview_id is not None:
        try:
            persist_generated_questions(
                session,
                interview_id=request.interview_id,
                parsed_jd=parsed_jd,
                questions=questions,
            )
        except InterviewSessionNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    return GeneratedQuestionResponse(
        candidate_profile=profile,
        questions=questions,
        interview_id=request.interview_id,
    )


@router.post("/", response_model=InterviewResponse, status_code=201)
def create_interview(
    payload: InterviewCreateRequest,
    session: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> InterviewResponse:
    _owned_document(session, payload.document_id, current_user)
    interview = InterviewSession(
        user_id=current_user.id,
        document_id=payload.document_id,
        job_description=payload.job_description,
        target_role=payload.target_role or parse_job_description(payload.job_description).job_title,
        interview_status="created",
    )
    session.add(interview)
    session.commit()
    session.refresh(interview)
    return _interview_response(interview)


@router.get("/", response_model=list[InterviewResponse])
def list_interviews(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    session: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[InterviewResponse]:
    interviews = session.scalars(
        select(InterviewSession)
        .where(InterviewSession.user_id == current_user.id)
        .order_by(InterviewSession.created_at.desc())
        .offset(skip)
        .limit(limit)
    ).all()
    return [_interview_response(interview) for interview in interviews]


@router.get("/{interview_id}", response_model=InterviewResponse)
def get_interview(
    interview_id: UUID,
    session: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> InterviewResponse:
    return _interview_response(_owned_interview(session, interview_id, current_user))


@router.patch("/{interview_id}/status", response_model=InterviewResponse)
def update_interview_status(
    interview_id: UUID,
    payload: InterviewStatusRequest,
    session: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> InterviewResponse:
    interview = _owned_interview(session, interview_id, current_user)
    new_status = payload.status
    if new_status not in {"created", "in_progress", "completed", "cancelled"}:
        raise HTTPException(status_code=422, detail="Invalid interview status")

    current_status = interview.interview_status
    if new_status != current_status and new_status not in ALLOWED_TRANSITIONS.get(current_status, set()):
        raise HTTPException(status_code=409, detail="Invalid interview status transition")

    now = datetime.now(UTC)
    interview.interview_status = new_status
    interview.updated_at = now
    if new_status == "in_progress" and interview.started_at is None:
        interview.started_at = now
    if new_status == "completed" and interview.completed_at is None:
        interview.completed_at = now
    if new_status in {"completed", "cancelled"}:
        stop_for_interview(session, interview_id=interview_id, now=now)
    session.commit()
    session.refresh(interview)
    return _interview_response(interview)


@router.delete("/{interview_id}", status_code=204)
def delete_interview(
    interview_id: UUID,
    session: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> None:
    interview = _owned_interview(session, interview_id, current_user)
    session.delete(interview)
    session.commit()


@router.get("/{interview_id}/questions", response_model=InterviewQuestionListResponse)
def list_interview_questions(
    interview_id: UUID,
    session: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> InterviewQuestionListResponse:
    _owned_interview(session, interview_id, current_user)
    questions = session.scalars(
        select(InterviewQuestion)
        .where(InterviewQuestion.interview_id == interview_id)
        .order_by(InterviewQuestion.question_order.asc())
    ).all()
    return InterviewQuestionListResponse(
        interview_id=interview_id,
        questions=[
            InterviewQuestionResponse(
                id=question.id,
                question_text=question.question_text,
                category=question.category,
                difficulty=question.difficulty,
                supporting_evidence=question.supporting_evidence,
                question_order=question.question_order,
            )
            for question in questions
        ],
    )


@router.get("/{interview_id}/live-state", response_model=LiveInterviewStateResponse)
def read_live_interview_state(
    interview_id: UUID,
    session: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> LiveInterviewStateResponse:
    """Return persisted state so the owner can display or recover a live session."""
    try:
        return _live_response(get_live_state(session, interview_id=interview_id, user_id=current_user.id))
    except LiveInterviewNotFound as exc:
        raise HTTPException(status_code=404, detail="Interview was not found") from exc


@router.post("/{interview_id}/next-question", response_model=LiveInterviewStateResponse)
def advance_live_interview(
    interview_id: UUID,
    session: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> LiveInterviewStateResponse:
    """Start or recover the current saved question without regenerating the question set."""
    try:
        state = next_question(session, interview_id=interview_id, user_id=current_user.id)
    except LiveInterviewNotFound as exc:
        raise HTTPException(status_code=404, detail="Interview was not found") from exc
    except LiveInterviewClosed as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _live_response(state)


@router.post("/{interview_id}/end", response_model=LiveInterviewStateResponse)
def complete_live_interview(
    interview_id: UUID,
    status: str = Query(default="completed", pattern="^(completed|cancelled)$"),
    session: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> LiveInterviewStateResponse:
    """Persist completion or cancellation for an owned interview."""
    try:
        state = end_interview(
            session,
            interview_id=interview_id,
            user_id=current_user.id,
            status=status,
        )
    except LiveInterviewNotFound as exc:
        raise HTTPException(status_code=404, detail="Interview was not found") from exc
    except LiveInterviewClosed as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _live_response(state)


@router.post(
    "/{interview_id}/answers",
    response_model=InterviewAnswerResponse,
    status_code=201,
)
def save_interview_answer(
    interview_id: UUID,
    payload: InterviewAnswerCreate,
    session: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> InterviewAnswerResponse:
    """Persist a typed or transcribed answer against this user's saved question."""
    interview = _owned_interview(session, interview_id, current_user)
    if interview.interview_status != "in_progress":
        raise HTTPException(status_code=409, detail="Interview is not accepting answers")
    question = session.get(InterviewQuestion, payload.question_id)
    if question is None or question.interview_id != interview.id:
        raise HTTPException(status_code=404, detail="Question was not found for this interview")

    answer = InterviewAnswer(
        interview_id=interview.id,
        question_id=question.id,
        answer_text=payload.answer_text,
        answer_duration=payload.answer_duration,
    )
    session.add(answer)
    session.commit()
    session.refresh(answer)
    return InterviewAnswerResponse.model_validate(answer)


@router.get(
    "/{interview_id}/answers",
    response_model=list[InterviewAnswerResponse],
)
def list_interview_answers(
    interview_id: UUID,
    session: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[InterviewAnswerResponse]:
    """List saved answers for an interview owned by the authenticated user."""
    _owned_interview(session, interview_id, current_user)
    answers = session.scalars(
        select(InterviewAnswer)
        .where(InterviewAnswer.interview_id == interview_id)
        .order_by(InterviewAnswer.created_at, InterviewAnswer.id)
    ).all()
    return [InterviewAnswerResponse.model_validate(answer) for answer in answers]


@router.post(
    "/{interview_id}/evaluation",
    response_model=InterviewEvaluationResponse,
)
def evaluate_interview(
    interview_id: UUID,
    request: Request,
    session: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> InterviewEvaluationResponse:
    """Evaluate a completed interview's saved answers and persist the report."""
    interview = _owned_interview(session, interview_id, current_user)
    if interview.interview_status != "completed":
        raise HTTPException(status_code=409, detail="Complete the interview before evaluation")
    try:
        report = evaluate_completed_interview(
            session,
            interview=interview,
            settings=request.app.state.settings,
        )
    except EvaluationInputInvalid as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except EvaluationProviderUnavailable as exc:
        raise HTTPException(status_code=503, detail="Evaluation provider is unavailable") from exc
    except EvaluationGenerationFailed as exc:
        if exc.stage == "evidence_validation":
            detail = (
                "Evaluation evidence could not be verified against the saved answers. "
                "No report was saved; you can safely retry."
            )
        else:
            detail = (
                "The evaluation provider could not return a complete report. "
                "You can safely retry."
            )
        raise HTTPException(status_code=502, detail=detail) from exc
    except EvaluationPersistenceFailed as exc:
        raise HTTPException(
            status_code=503,
            detail="The validated evaluation could not be saved. You can safely retry.",
        ) from exc
    return InterviewEvaluationResponse.model_validate(report)


@router.get(
    "/{interview_id}/evaluation",
    response_model=InterviewEvaluationResponse,
)
def get_interview_evaluation(
    interview_id: UUID,
    session: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> InterviewEvaluationResponse:
    """Return the saved evaluation report for an owned interview."""
    _owned_interview(session, interview_id, current_user)
    report = session.scalar(
        select(EvaluationReport).where(EvaluationReport.interview_id == interview_id)
    )
    if report is None:
        raise HTTPException(status_code=404, detail="Interview evaluation was not found")
    return InterviewEvaluationResponse.model_validate(report)
