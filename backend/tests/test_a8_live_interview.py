"""A8 live state, sequencing, transcript idempotency, and authorization tests."""

from collections.abc import Generator
from uuid import uuid4

import pytest
from backend.app.auth.passwords import hash_password
from backend.app.core.config import Settings
from backend.app.db.base import Base
from backend.app.db.session import SessionLocal, create_database_engine, get_db
from backend.app.interview.engine import (
    LiveInterviewNotFound,
    end_interview,
    get_live_state,
    next_question,
    process_candidate_turn,
)
from backend.app.main import create_app
from backend.app.models import (
    InterviewAnswer,
    InterviewQuestion,
    InterviewSession,
    User,
)
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session


@pytest.fixture
def live_db(tmp_path) -> Generator[tuple[Session, object, object, object], None, None]:
    engine = create_database_engine(f"sqlite:///{tmp_path / 'a8.db'}")
    Base.metadata.create_all(engine)
    session = SessionLocal(bind=engine)
    owner = User(
        name="Test Candidate",
        email="a8-owner@example.test",
        hashed_password=hash_password("TestPassword123!"),
    )
    session.add(owner)
    session.flush()
    interview = InterviewSession(
        user_id=owner.id,
        job_description="Python role",
        target_role="Engineer",
        interview_status="created",
    )
    session.add(interview)
    session.flush()
    questions = [
        InterviewQuestion(
            interview_id=interview.id,
            question_text=text,
            category=category,
            difficulty="medium",
            supporting_evidence=["Resume evidence"],
            question_order=order,
        )
        for order, category, text in [
            (1, "technical", "How would you test this API?"),
            (2, "introduction", "Tell me about yourself."),
            (3, "behavioural", "Describe a challenge you solved."),
            (4, "resume_based", "Tell me about your Python project."),
        ]
    ]
    session.add_all(questions)
    session.commit()
    yield session, engine, owner, interview
    session.close()
    engine.dispose()


def test_question_sequence_follows_stages_and_never_reasks_saved_questions(live_db) -> None:
    session, _engine, owner, interview = live_db
    first = next_question(session, interview_id=interview.id, user_id=owner.id)
    recovered = next_question(session, interview_id=interview.id, user_id=owner.id)
    assert first.current_question is not None
    assert first.current_question.category == "introduction"
    assert recovered.current_question == first.current_question
    assert recovered.questions_asked == 1

    process_candidate_turn(
        session,
        interview_id=interview.id,
        user_id=owner.id,
        transcript="I am a candidate.",
        settings=Settings(_env_file=None),
        followup_decider=lambda *_: None,
    )
    next_state = get_live_state(session, interview_id=interview.id, user_id=owner.id)
    assert next_state.stage == "resume_based"
    assert next_state.current_question is not None
    assert next_state.current_question.category == "resume_based"


def test_followups_are_relevant_and_limited_to_two_per_main_question(live_db) -> None:
    session, _engine, owner, interview = live_db
    next_question(session, interview_id=interview.id, user_id=owner.id)
    decide = lambda *_: "What specific step did you take?"
    for turn in range(2):
        state, instruction = process_candidate_turn(
            session,
            interview_id=interview.id,
            user_id=owner.id,
            transcript=f"I answered the introduction question, detail {turn}.",
            settings=Settings(_env_file=None),
            followup_decider=decide,
        )
        assert state.followup_count == turn + 1
        assert "What specific step did you take?" in (instruction or "")

    state, instruction = process_candidate_turn(
        session,
        interview_id=interview.id,
        user_id=owner.id,
        transcript="Here is the specific step.",
        settings=Settings(_env_file=None),
        followup_decider=decide,
    )
    assert state.followup_count == 0
    assert state.current_question is not None
    assert state.current_question.category == "resume_based"
    assert "Tell me about your Python project." in (instruction or "")


def test_transcript_persistence_is_idempotent_after_reconnect(live_db) -> None:
    session, _engine, owner, interview = live_db
    next_question(session, interview_id=interview.id, user_id=owner.id)
    answer_text = "I am a candidate interested in this role."
    first_state, _instruction = process_candidate_turn(
        session,
        interview_id=interview.id,
        user_id=owner.id,
        transcript=answer_text,
        settings=Settings(_env_file=None),
        followup_decider=lambda *_: "Could you clarify one detail?",
    )
    before = get_live_state(session, interview_id=interview.id, user_id=owner.id)
    assert first_state.followup_count == 1
    replay_state, _instruction = process_candidate_turn(
        session,
        interview_id=interview.id,
        user_id=owner.id,
        transcript=answer_text,
        settings=Settings(_env_file=None),
        followup_decider=lambda *_: None,
    )
    answers = session.scalars(select(InterviewAnswer).where(InterviewAnswer.interview_id == interview.id)).all()
    assert len(answers) == 1
    assert replay_state.current_question == before.current_question
    assert replay_state.followup_count == 1


def test_candidate_question_prompt_and_interview_completion(live_db) -> None:
    session, _engine, owner, interview = live_db
    for _ in range(4):
        state = next_question(session, interview_id=interview.id, user_id=owner.id)
        assert state.current_question is not None
        process_candidate_turn(
            session,
            interview_id=interview.id,
            user_id=owner.id,
            transcript=f"Answer for {state.current_question.question_order}",
            settings=Settings(_env_file=None),
            followup_decider=lambda *_: None,
        )
    state = get_live_state(session, interview_id=interview.id, user_id=owner.id)
    assert state.stage == "candidate_questions"
    assert state.current_question is not None
    assert state.current_question.question_text.startswith("What questions")
    closing, instruction = process_candidate_turn(
        session,
        interview_id=interview.id,
        user_id=owner.id,
        transcript="What is the team culture?",
        settings=Settings(_env_file=None),
    )
    assert closing.stage == "closing"
    assert instruction == "closing"
    completed = end_interview(session, interview_id=interview.id, user_id=owner.id)
    assert completed.status == "completed"
    assert completed.completed_at is not None


def test_closing_turn_completes_interview_after_uninterrupted_speech(live_db, monkeypatch) -> None:
    import backend.app.db.session as db_session_module
    from backend.app.interview.engine import complete_voice_interview

    session, engine, owner, interview = live_db
    for _ in range(4):
        state = next_question(session, interview_id=interview.id, user_id=owner.id)
        process_candidate_turn(
            session,
            interview_id=interview.id,
            user_id=owner.id,
            transcript=f"Answer {state.questions_asked}",
            settings=Settings(_env_file=None),
            followup_decider=lambda *_: None,
        )
    process_candidate_turn(
        session,
        interview_id=interview.id,
        user_id=owner.id,
        transcript="No questions for now.",
        settings=Settings(_env_file=None),
    )
    assert get_live_state(session, interview_id=interview.id, user_id=owner.id).stage == "closing"

    original_session_local = db_session_module.SessionLocal
    monkeypatch.setattr(db_session_module, "SessionLocal", lambda **_kwargs: original_session_local(bind=engine))
    monkeypatch.setattr(db_session_module, "get_engine", lambda: engine)
    complete_voice_interview(interview.id)
    session.expire_all()
    assert get_live_state(session, interview_id=interview.id, user_id=owner.id).status == "completed"


def test_live_state_and_actions_enforce_interview_ownership(live_db) -> None:
    session, _engine, _owner, interview = live_db
    other_user = User(
        name="Other User",
        email="a8-other@example.test",
        hashed_password=hash_password("TestPassword123!"),
    )
    session.add(other_user)
    session.commit()
    with pytest.raises(LiveInterviewNotFound):
        get_live_state(session, interview_id=interview.id, user_id=other_user.id)
    with pytest.raises(LiveInterviewNotFound):
        next_question(session, interview_id=interview.id, user_id=uuid4())


def test_authenticated_live_state_question_and_end_endpoints(live_db) -> None:
    session, engine, owner, interview = live_db
    settings = Settings(_env_file=None, jwt_secret="a8-api-test-secret-that-is-at-least-32-bytes")
    application = create_app(settings)

    def override_db():
        with SessionLocal(bind=engine) as request_session:
            yield request_session

    application.dependency_overrides[get_db] = override_db
    with TestClient(application) as client:
        login = client.post(
            "/api/auth/login",
            json={"email": owner.email, "password": "TestPassword123!"},
        )
        assert login.status_code == 200
        client.headers.update({"Authorization": f"Bearer {login.json()['access_token']}"})

        initial = client.get(f"/api/interviews/{interview.id}/live-state")
        assert initial.status_code == 200
        assert initial.json()["current_question"] is None

        current = client.post(f"/api/interviews/{interview.id}/next-question")
        assert current.status_code == 200
        assert current.json()["status"] == "in_progress"
        assert current.json()["stage"] == "introduction"
        assert current.json()["current_question"]["question_text"] == "Tell me about yourself."

        ended = client.post(f"/api/interviews/{interview.id}/end")
        assert ended.status_code == 200
        assert ended.json()["status"] == "completed"
        assert ended.json()["completed_at"] is not None


def test_pipecat_turn_processor_persists_before_forwarding_context(monkeypatch) -> None:
    import asyncio

    import backend.app.voice.turn_processor as turn_processor_module
    from pipecat.frames.frames import LLMContextFrame
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.processors.frame_processor import FrameDirection

    calls: list[tuple[object, str]] = []
    forwarded: list[object] = []

    def persist(interview_id, transcript, _settings):
        calls.append((interview_id, transcript))
        return "Ask the next saved question."

    async def forward(frame, _direction):
        forwarded.append(frame)

    monkeypatch.setattr(turn_processor_module, "process_voice_turn", persist)
    interview_id = uuid4()
    processor = turn_processor_module.LiveInterviewTurnProcessor(
        interview_id=interview_id,
        settings=Settings(_env_file=None),
    )
    monkeypatch.setattr(processor, "push_frame", forward)
    context = LLMContext()
    context.add_message({"role": "user", "content": "My response is based on the project."})
    frame = LLMContextFrame(context)

    async def scenario() -> None:
        await processor.process_frame(frame, FrameDirection.DOWNSTREAM)
        await processor.process_frame(frame, FrameDirection.DOWNSTREAM)

    asyncio.run(scenario())
    assert calls == [(interview_id, "My response is based on the project.")]
    assert forwarded == [frame, frame]
    assert context.get_messages()[-1]["content"].startswith("A8_LIVE_INSTRUCTION:")


def test_interim_transcript_does_not_persist_and_repeated_answer_on_next_turn_is_kept(monkeypatch) -> None:
    import asyncio

    import backend.app.voice.turn_processor as turn_processor_module
    from pipecat.frames.frames import InterimTranscriptionFrame, LLMContextFrame
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.processors.frame_processor import FrameDirection

    calls: list[str] = []
    monkeypatch.setattr(
        turn_processor_module,
        "process_voice_turn",
        lambda _interview_id, transcript, _settings: calls.append(transcript),
    )
    processor = turn_processor_module.LiveInterviewTurnProcessor(
        interview_id=uuid4(), settings=Settings(_env_file=None)
    )
    monkeypatch.setattr(processor, "push_frame", lambda *_args: asyncio.sleep(0))
    context = LLMContext()

    async def scenario() -> None:
        await processor.process_frame(
            InterimTranscriptionFrame("partial answer", "test", 0),
            FrameDirection.DOWNSTREAM,
        )
        context.add_message({"role": "user", "content": "Same spoken words"})
        frame_one = LLMContextFrame(context)
        await processor.process_frame(frame_one, FrameDirection.DOWNSTREAM)
        await processor.process_frame(frame_one, FrameDirection.DOWNSTREAM)
        context.add_message({"role": "assistant", "content": "Follow-up"})
        context.add_message({"role": "user", "content": "Same spoken words"})
        await processor.process_frame(LLMContextFrame(context), FrameDirection.DOWNSTREAM)

    asyncio.run(scenario())
    assert calls == ["Same spoken words", "Same spoken words"]
