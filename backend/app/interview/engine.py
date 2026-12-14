"""Persistent state transitions and saved-question sequencing for live interviews."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from backend.app.core.config import Settings
from backend.app.models import (
    InterviewAnswer,
    InterviewQuestion,
    InterviewSession,
    User,
)
from backend.app.vision.session_service import stop_for_interview
from groq import Groq
from loguru import logger
from sqlalchemy import select
from sqlalchemy.orm import Session

FOLLOWUP_LIMIT = 2
_STAGE_ORDER = {
    "introduction": 0,
    "resume_based": 1,
    "behavioural": 2,
    "technical_job_related": 3,
}
_QUESTION_STAGE = {
    "introduction": "introduction",
    "resume_based": "resume_based",
    "technical": "technical_job_related",
    "jd_resume_match": "technical_job_related",
    "behavioural": "behavioural",
}


class LiveInterviewNotFound(ValueError):
    """The live interview does not exist or is not owned by the requester."""


class LiveInterviewClosed(ValueError):
    """The interview has already been closed."""


@dataclass(frozen=True)
class LiveQuestion:
    """Current saved or stage-transition question returned to the client."""

    id: UUID | None
    question_text: str
    category: str
    question_order: int | None


@dataclass(frozen=True)
class LiveInterviewState:
    """Persisted progress safe to return to the owning user's browser."""

    interview_id: UUID
    status: str
    stage: str
    current_question: LiveQuestion | None
    followup_count: int
    questions_asked: int
    total_questions: int
    started_at: datetime | None
    completed_at: datetime | None


def _owned_interview(session: Session, interview_id: UUID, user_id: UUID) -> InterviewSession:
    interview = session.get(InterviewSession, interview_id)
    if interview is None or interview.user_id != user_id:
        raise LiveInterviewNotFound("Interview was not found")
    return interview


def _question_stage(category: str) -> str:
    return _QUESTION_STAGE.get(category.casefold(), "technical_job_related")


def _ordered_questions(session: Session, interview_id: UUID) -> list[InterviewQuestion]:
    rows = session.scalars(
        select(InterviewQuestion).where(InterviewQuestion.interview_id == interview_id)
    ).all()
    return sorted(
        rows,
        key=lambda item: (_STAGE_ORDER.get(_question_stage(item.category), 3), item.question_order),
    )


def _state(session: Session, interview: InterviewSession) -> LiveInterviewState:
    questions = _ordered_questions(session, interview.id)
    current = session.get(InterviewQuestion, interview.current_question_id) if interview.current_question_id else None
    if current is not None and current.interview_id != interview.id:
        current = None
    stage_prompt = {
        "candidate_questions": "What questions do you have for me about the role or interview?",
        "closing": "Thank you for your time. That concludes the mock interview.",
    }
    current_question = (
        LiveQuestion(
            id=current.id,
            question_text=current.question_text,
            category=current.category,
            question_order=current.question_order,
        )
        if current is not None
        else LiveQuestion(
            id=None,
            question_text=stage_prompt[interview.interview_stage],
            category=interview.interview_stage,
            question_order=None,
        )
        if interview.interview_stage in stage_prompt
        else None
    )
    asked = sum(question.asked_at is not None for question in questions)
    return LiveInterviewState(
        interview_id=interview.id,
        status=interview.interview_status,
        stage=interview.interview_stage,
        current_question=current_question,
        followup_count=interview.current_followup_count,
        questions_asked=asked,
        total_questions=len(questions),
        started_at=interview.started_at,
        completed_at=interview.completed_at,
    )


def next_question(session: Session, *, interview_id: UUID, user_id: UUID) -> LiveInterviewState:
    """Return the current unanswered saved question or mark the next saved question active."""
    interview = _owned_interview(session, interview_id, user_id)
    if interview.interview_status not in {"created", "in_progress"}:
        raise LiveInterviewClosed("This interview is already closed")
    now = datetime.now(UTC)
    if interview.started_at is None:
        interview.started_at = now
    interview.interview_status = "in_progress"

    if interview.current_question_id is None and interview.interview_stage not in {"candidate_questions", "closing"}:
        questions = _ordered_questions(session, interview.id)
        question = next((item for item in questions if item.asked_at is None), None)
        if question is not None:
            question.asked_at = now
            interview.current_question_id = question.id
            interview.interview_stage = _question_stage(question.category)
            interview.current_followup_count = 0
        else:
            interview.interview_stage = "candidate_questions"
            interview.current_followup_count = 0
    interview.updated_at = now
    session.commit()
    session.refresh(interview)
    return _state(session, interview)


def _fingerprint(interview_id: UUID, question_id: UUID, transcript: str) -> str:
    normalized = re.sub(r"\s+", " ", transcript).strip().casefold()
    return hashlib.sha256(f"{interview_id}:{question_id}:{normalized}".encode()).hexdigest()


def _followup_decision(
    settings: Settings,
    question: InterviewQuestion,
    answer: str,
) -> str | None:
    """Ask Groq for one concise clarification only when the answer needs it."""
    if settings.groq_api_key is None:
        return None
    try:
        client = Groq(api_key=settings.groq_api_key.get_secret_value())
        result = client.chat.completions.create(
            model=settings.groq_model,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "Assess whether the candidate's answer needs one brief clarification. "
                        "Return JSON with keys needs_follow_up (boolean) and follow_up_question "
                        "(string or null). Ask only about information missing from this answer; "
                        "do not assume facts, skills, or experience. If the answer is adequate, "
                        "set needs_follow_up=false and follow_up_question=null."
                    ),
                },
                {
                    "role": "user",
                    "content": json.dumps(
                        {"interview_question": question.question_text, "candidate_answer": answer}
                    ),
                },
            ],
            response_format={"type": "json_object"},
            temperature=0.1,
            max_tokens=180,
        )
        payload = json.loads(result.choices[0].message.content or "{}")
        followup = payload.get("follow_up_question")
        if payload.get("needs_follow_up") is True and isinstance(followup, str):
            followup = followup.strip()
            return followup[:1000] if followup else None
    except Exception:
        # Provider failure must not lose the candidate's answer or block the interview.
        return None
    return None


def process_candidate_turn(
    session: Session,
    *,
    interview_id: UUID,
    user_id: UUID,
    transcript: str,
    settings: Settings,
    followup_decider: Any = _followup_decision,
) -> tuple[LiveInterviewState, str | None]:
    """Persist one final transcript, then choose a follow-up or the next saved question."""
    text = transcript.strip()
    if not text:
        raise ValueError("Candidate transcript is empty")
    interview = _owned_interview(session, interview_id, user_id)
    if interview.interview_status != "in_progress":
        raise LiveInterviewClosed("This interview is not accepting answers")

    current = (
        session.get(InterviewQuestion, interview.current_question_id)
        if interview.current_question_id
        else None
    )
    if current is None or current.interview_id != interview.id:
        # Candidate-question and closing stages are conversational transitions,
        # not candidate answers to a fabricated saved question.
        interview.interview_stage = "closing"
        interview.updated_at = datetime.now(UTC)
        session.commit()
        return _state(session, interview), "closing"

    fingerprint = _fingerprint(interview.id, current.id, text)
    duplicate = session.scalar(
        select(InterviewAnswer).where(InterviewAnswer.turn_fingerprint == fingerprint)
    )
    if duplicate is not None:
        return _state(session, interview), None

    stage = interview.interview_stage
    answer = InterviewAnswer(
        interview_id=interview.id,
        question_id=current.id,
        answer_text=text,
        answer_stage=stage,
        turn_fingerprint=fingerprint,
    )
    session.add(answer)
    session.flush()

    followup = None
    if interview.current_followup_count < FOLLOWUP_LIMIT:
        followup = followup_decider(settings, current, text)
    if followup:
        interview.current_followup_count += 1
        interview.updated_at = datetime.now(UTC)
        session.commit()
        state = _state(session, interview)
        return state, f"Briefly acknowledge the candidate, then ask exactly this follow-up and wait: {followup}"

    interview.current_question_id = None
    interview.current_followup_count = 0
    session.flush()
    state = next_question(session, interview_id=interview.id, user_id=user_id)
    if state.current_question is not None:
        if state.stage == "candidate_questions":
            instruction = "Briefly acknowledge the candidate's last answer, then ask: What questions do you have for me about the role or interview?"
        elif state.stage == "closing":
            instruction = "Thank the candidate and say the mock interview is complete."
        else:
            instruction = (
                "Briefly acknowledge the candidate, then ask exactly this next saved question and wait: "
                + state.current_question.question_text
            )
    else:
        instruction = "Briefly acknowledge the answer and continue the interview naturally."
    return state, instruction


def get_live_state(session: Session, *, interview_id: UUID, user_id: UUID) -> LiveInterviewState:
    """Read resumable state for an interview owned by the authenticated user."""
    interview = _owned_interview(session, interview_id, user_id)
    return _state(session, interview)


def end_interview(
    session: Session, *, interview_id: UUID, user_id: UUID, status: str = "completed"
) -> LiveInterviewState:
    """Complete or cancel an owned interview and persist its end timestamp."""
    if status not in {"completed", "cancelled"}:
        raise ValueError("Final interview status must be completed or cancelled")
    interview = _owned_interview(session, interview_id, user_id)
    if interview.interview_status in {"completed", "cancelled"}:
        if interview.interview_status != status:
            raise LiveInterviewClosed("This interview is already closed")
        stop_for_interview(session, interview_id=interview_id)
        session.commit()
        return _state(session, interview)
    now = datetime.now(UTC)
    interview.interview_status = status
    interview.completed_at = now
    interview.updated_at = now
    stop_for_interview(session, interview_id=interview_id, now=now)
    session.commit()
    session.refresh(interview)
    return _state(session, interview)


def process_voice_turn(interview_id: UUID, transcript: str, settings: Settings) -> str | None:
    """Open an isolated database session for a Pipecat transcript callback."""
    from backend.app.db.session import SessionLocal, get_engine

    with SessionLocal(bind=get_engine()) as session:
        interview = session.get(InterviewSession, interview_id)
        if interview is None:
            return None
        _state_value, instruction = process_candidate_turn(
            session,
            interview_id=interview_id,
            user_id=interview.user_id,
            transcript=transcript,
            settings=settings,
        )
        logger.info("voice_timing answer_persistence_completed")
        if _state_value.current_question is not None:
            logger.info("voice_timing next_question_started")
        return instruction


def complete_voice_interview(interview_id: UUID) -> None:
    """Complete the interview after its non-interrupted closing turn is spoken."""
    from backend.app.db.session import SessionLocal, get_engine

    with SessionLocal(bind=get_engine()) as session:
        interview = session.get(InterviewSession, interview_id)
        if interview is None or interview.interview_stage != "closing":
            return
        end_interview(
            session,
            interview_id=interview_id,
            user_id=interview.user_id,
            status="completed",
        )


def initial_voice_instruction(interview_id: UUID) -> str | None:
    """Mark or recover the current saved question before the bot speaks its opening."""
    from backend.app.db.session import SessionLocal, get_engine

    with SessionLocal(bind=get_engine()) as session:
        interview = session.get(InterviewSession, interview_id)
        if interview is None:
            return None
        state = next_question(session, interview_id=interview_id, user_id=interview.user_id)
        if state.current_question is None:
            return "Welcome the candidate and ask what questions they have about the role."
        if state.stage == "candidate_questions":
            return "Welcome back. Ask: What questions do you have for me about the role or interview?"
        return (
            "Begin or resume the interview. Briefly welcome the candidate, then ask exactly this "
            "saved question and wait: " + state.current_question.question_text
        )
