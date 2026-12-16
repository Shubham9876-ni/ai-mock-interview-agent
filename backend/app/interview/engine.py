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
# The follow-up check runs while the candidate waits for the bot's reply, so it
# is bounded: one attempt, a short timeout, and the interview simply moves on
# if Groq is slow, rate limited or unavailable.
FOLLOWUP_TIMEOUT_SECONDS = 6.0
FOLLOWUP_MAX_COMPLETION_TOKENS = 300

# A short reply that explicitly asks to move on ("Next question, please",
# "Can we move on?", "Skip this one"). It is still saved as the answer, but it
# is not sent for a follow-up: asking a follow-up after it makes the candidate
# repeat themselves.
_SKIP_REQUEST = re.compile(
    r"\b(?:next question|next one|move on|moving on|skip(?:\s+(?:this|that|it))?)\b",
    re.IGNORECASE,
)
_SKIP_REQUEST_MAX_WORDS = 8


def is_skip_request(transcript: str) -> bool:
    """Whether a candidate turn is only a short request to move to the next question."""
    words = re.findall(r"[a-z0-9']+", transcript.casefold())
    return 0 < len(words) <= _SKIP_REQUEST_MAX_WORDS and bool(_SKIP_REQUEST.search(transcript))


def low_latency_reasoning_effort(model: str) -> str | None:
    """Groq reasoning effort for interview replies, or None if the model has none.

    The GPT-OSS models reason before answering (Groq's default effort is
    "medium"), and those reasoning tokens add latency and count against the
    tokens-per-minute limit. Short spoken interview turns need little
    reasoning. Other models reject the parameter, so it is only set here.
    """
    return "low" if model.startswith("openai/gpt-oss") else None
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


def _owned_interview(
    session: Session, interview_id: UUID, user_id: UUID, *, lock: bool = False
) -> InterviewSession:
    # ``lock`` takes a row lock (PostgreSQL) so two turns for the same interview
    # cannot interleave their reads and writes. SQLite ignores it.
    interview = session.get(InterviewSession, interview_id, with_for_update=lock)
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
        "candidate_questions": CANDIDATE_QUESTIONS_PROMPT,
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


CANDIDATE_QUESTIONS_PROMPT = "What questions do you have for me about the role or interview?"
_QUESTION_IS_READ_OUT = (
    " Do not ask, repeat, or hint at any question yourself: the next interview question is "
    "read out word for word right after your sentence."
)
ACKNOWLEDGE_ONLY_INSTRUCTION = (
    "In one short sentence, acknowledge the candidate's answer neutrally and specifically."
    + _QUESTION_IS_READ_OUT
)
CANDIDATE_QUESTION_INSTRUCTION = (
    "The candidate has just replied to your invitation to ask questions. If they asked about "
    "the role, the team, or this interview, answer briefly and honestly using only the job "
    "description; if the job description does not say, tell them you do not have that detail. "
    "If they have no questions, simply acknowledge that. Then thank the candidate and say the "
    "mock interview is complete. Do not ask any further interview questions."
)
CLOSING_REPLY_INSTRUCTION = (
    "The interview is closing. Respond briefly and politely to what the candidate just said, "
    "using only the job description for any facts, then thank them and say the mock interview "
    "is complete. Do not ask any further interview questions."
)


@dataclass(frozen=True)
class TurnOutcome:
    """What one processed candidate turn changed, for the voice layer."""

    state: LiveInterviewState
    instruction: str | None
    answer_id: UUID | None
    # The question or follow-up the bot is now told to ask, if any.
    prompt: str | None = None
    duplicate: bool = False
    # Whether the voice layer reads ``prompt`` out word for word after the
    # LLM's acknowledgement (the LLM itself is told not to ask it).
    speak_prompt: bool = False


def _fingerprint(interview_id: UUID, turn_key: str, transcript: str) -> str:
    """Identify one candidate turn event so a replay of that event is stored once.

    ``turn_key`` identifies the event (the voice layer passes a per-session turn
    id). Without one, the answer slot (question plus follow-up position) is used:
    every saved answer moves the slot on, so the same words spoken again on a
    later turn get a different fingerprint and are kept.
    """
    normalized = re.sub(r"\s+", " ", transcript).strip().casefold()
    return hashlib.sha256(f"{interview_id}:{turn_key}:{normalized}".encode()).hexdigest()


def _followup_decision(
    settings: Settings,
    question: InterviewQuestion,
    answer: str,
) -> str | None:
    """Ask Groq for one concise clarification only when the answer needs it."""
    if settings.groq_api_key is None:
        return None
    try:
        client = Groq(
            api_key=settings.groq_api_key.get_secret_value(),
            timeout=FOLLOWUP_TIMEOUT_SECONDS,
            max_retries=0,
        )
        effort = low_latency_reasoning_effort(settings.groq_model)
        options: dict[str, Any] = {"reasoning_effort": effort} if effort else {}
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
            # Reasoning models spend part of this budget thinking; too small a
            # budget silently returns no JSON (and so never a follow-up).
            max_completion_tokens=FOLLOWUP_MAX_COMPLETION_TOKENS,
            **options,
        )
        payload = json.loads(result.choices[0].message.content or "{}")
        followup = payload.get("follow_up_question")
        if payload.get("needs_follow_up") is True and isinstance(followup, str):
            followup = followup.strip()
            return followup[:1000] if followup else None
    except Exception as exc:
        # Provider failure must not lose the candidate's answer or block the interview.
        logger.warning("voice_followup_check_failed error={}", type(exc).__name__)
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
    turn_id: str | None = None,
) -> tuple[LiveInterviewState, str | None]:
    """Persist one final transcript, then choose a follow-up or the next saved question."""
    outcome = handle_candidate_turn(
        session,
        interview_id=interview_id,
        user_id=user_id,
        transcript=transcript,
        settings=settings,
        followup_decider=followup_decider,
        turn_id=turn_id,
    )
    return outcome.state, outcome.instruction


def handle_candidate_turn(
    session: Session,
    *,
    interview_id: UUID,
    user_id: UUID,
    transcript: str,
    settings: Settings,
    followup_decider: Any = _followup_decision,
    turn_id: str | None = None,
) -> TurnOutcome:
    """Like :func:`process_candidate_turn`, also reporting the saved answer's id."""
    text = transcript.strip()
    if not text:
        raise ValueError("Candidate transcript is empty")
    interview = _owned_interview(session, interview_id, user_id, lock=True)
    if interview.interview_status != "in_progress":
        raise LiveInterviewClosed("This interview is not accepting answers")

    current = (
        session.get(InterviewQuestion, interview.current_question_id)
        if interview.current_question_id
        else None
    )
    if current is None or current.interview_id != interview.id:
        # Candidate-question and closing stages are conversational transitions,
        # not candidate answers to a fabricated saved question. The bot must
        # still reply to what was said (for example, answer the candidate's
        # question) before it closes.
        instruction = (
            CANDIDATE_QUESTION_INSTRUCTION
            if interview.interview_stage == "candidate_questions"
            else CLOSING_REPLY_INSTRUCTION
        )
        interview.interview_stage = "closing"
        interview.updated_at = datetime.now(UTC)
        session.commit()
        return TurnOutcome(_state(session, interview), instruction, None)

    turn_key = turn_id or f"{current.id}:{interview.current_followup_count}"
    fingerprint = _fingerprint(interview.id, turn_key, text)
    duplicate = session.scalar(
        select(InterviewAnswer).where(InterviewAnswer.turn_fingerprint == fingerprint)
    )
    if duplicate is not None:
        session.rollback()
        return TurnOutcome(_state(session, interview), None, duplicate.id, duplicate=True)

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
    if interview.current_followup_count < FOLLOWUP_LIMIT and not is_skip_request(text):
        followup = followup_decider(settings, current, text)
    if followup:
        interview.current_followup_count += 1
        interview.updated_at = datetime.now(UTC)
        session.commit()
        state = _state(session, interview)
        return TurnOutcome(
            state,
            ACKNOWLEDGE_ONLY_INSTRUCTION,
            answer.id,
            prompt=followup,
            speak_prompt=True,
        )

    return _advance_to_next_question(session, interview, user_id, answer.id)


def _advance_to_next_question(
    session: Session, interview: InterviewSession, user_id: UUID, answer_id: UUID
) -> TurnOutcome:
    """Move past the current question and build the instruction for what comes next."""
    interview.current_question_id = None
    interview.current_followup_count = 0
    session.flush()
    state = next_question(session, interview_id=interview.id, user_id=user_id)
    speak_prompt = state.current_question is not None and state.stage != "closing"
    if state.current_question is None:
        instruction = "Briefly acknowledge the answer and continue the interview naturally."
    elif state.stage == "closing":
        instruction = "Thank the candidate and say the mock interview is complete."
    else:
        # Saved questions and the candidate-questions prompt are read out word
        # for word after this acknowledgement, so the spoken question is the
        # one shown on screen.
        instruction = ACKNOWLEDGE_ONLY_INSTRUCTION
    prompt = state.current_question.question_text if state.current_question is not None else None
    return TurnOutcome(state, instruction, answer_id, prompt=prompt, speak_prompt=speak_prompt)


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


def process_voice_turn(
    interview_id: UUID,
    transcript: str,
    settings: Settings,
    turn_id: str | None = None,
) -> TurnOutcome | None:
    """Open an isolated database session for a Pipecat transcript callback."""
    from backend.app.db.session import SessionLocal, get_engine

    with SessionLocal(bind=get_engine()) as session:
        interview = session.get(InterviewSession, interview_id)
        if interview is None:
            return None
        outcome = handle_candidate_turn(
            session,
            interview_id=interview_id,
            user_id=interview.user_id,
            transcript=transcript,
            settings=settings,
            # Looked up at call time so tests can substitute the provider call.
            followup_decider=_followup_decision,
            turn_id=turn_id,
        )
        logger.info("voice_timing answer_persistence_completed")
        if outcome.state.current_question is not None:
            logger.info("voice_timing next_question_started")
        return outcome


def append_voice_continuation(interview_id: UUID, answer_id: UUID, transcript: str) -> bool:
    """Add speech that continued a saved answer before the bot's reply was heard.

    The candidate's words stay with the question they were answering instead of
    being saved as the answer to a question the candidate has not heard yet.
    """
    from backend.app.db.session import SessionLocal, get_engine

    text = transcript.strip()
    if not text:
        return False
    with SessionLocal(bind=get_engine()) as session:
        interview = session.get(InterviewSession, interview_id, with_for_update=True)
        answer = session.get(InterviewAnswer, answer_id)
        if (
            interview is None
            or interview.interview_status != "in_progress"
            or answer is None
            or answer.interview_id != interview_id
        ):
            return False
        answer.answer_text = f"{answer.answer_text} {text}"
        interview.updated_at = datetime.now(UTC)
        session.commit()
        logger.info("voice_timing answer_continuation_saved")
        return True


def skip_unheard_followup(
    interview_id: UUID, answer_id: UUID, transcript: str
) -> TurnOutcome | None:
    """Move on when the candidate asks for the next question over a pending follow-up.

    Used when the bot's follow-up was cut off before the candidate heard it and
    the candidate then asked to move on. Their words are added to the answer
    they belong to, and the interview advances instead of repeating the
    follow-up. Returns None (nothing changed) when no follow-up is pending.
    """
    from backend.app.db.session import SessionLocal, get_engine

    text = transcript.strip()
    if not text:
        return None
    with SessionLocal(bind=get_engine()) as session:
        interview = session.get(InterviewSession, interview_id, with_for_update=True)
        answer = session.get(InterviewAnswer, answer_id)
        if (
            interview is None
            or interview.interview_status != "in_progress"
            or interview.current_followup_count == 0
            or answer is None
            or answer.interview_id != interview_id
            or answer.question_id != interview.current_question_id
        ):
            session.rollback()
            return None
        answer.answer_text = f"{answer.answer_text} {text}"
        outcome = _advance_to_next_question(session, interview, interview.user_id, answer.id)
        logger.info("voice_timing pending_followup_skipped")
        return outcome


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


@dataclass(frozen=True)
class OpeningTurn:
    """The bot's first turn: what the LLM says, then the question read out."""

    instruction: str
    prompt: str | None = None


def initial_voice_instruction(interview_id: UUID) -> OpeningTurn | None:
    """Mark or recover the current saved question before the bot speaks its opening."""
    from backend.app.db.session import SessionLocal, get_engine

    with SessionLocal(bind=get_engine()) as session:
        interview = session.get(InterviewSession, interview_id)
        if interview is None:
            return None
        state = next_question(session, interview_id=interview_id, user_id=interview.user_id)
        if state.current_question is None:
            return OpeningTurn("Welcome the candidate and ask what questions they have about the role.")
        if state.stage == "candidate_questions":
            return OpeningTurn(
                "In one short sentence, welcome the candidate back." + _QUESTION_IS_READ_OUT,
                CANDIDATE_QUESTIONS_PROMPT,
            )
        return OpeningTurn(
            "Begin or resume the interview. In one or two short sentences, welcome the candidate "
            "and say the interview is starting." + _QUESTION_IS_READ_OUT,
            state.current_question.question_text,
        )
