"""Regression tests for live-interview turn reliability (audit items H1, H2, H3).

The turn processor tests run inside a real Pipecat pipeline, so interruptions
cancel frames exactly as they do in a live call. Providers are not called: the
follow-up decision is replaced and the database is a temporary SQLite file.
"""

import asyncio
import time
from collections.abc import Callable, Generator

import pytest
from pipecat.frames.frames import (
    EndFrame,
    InterimTranscriptionFrame,
    InterruptionFrame,
    LLMContextFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection
from pipecat.tests.utils import QueuedFrameProcessor
from pipecat.workers.runner import WorkerRunner
from sqlalchemy import select

from backend.app.auth.passwords import hash_password
from backend.app.core.config import Settings
from backend.app.db.base import Base
from backend.app.db.session import SessionLocal, create_database_engine
from backend.app.interview import engine as engine_module
from backend.app.interview.engine import (
    CANDIDATE_QUESTION_INSTRUCTION,
    CLOSING_REPLY_INSTRUCTION,
    complete_voice_interview,
    get_live_state,
    next_question,
    process_candidate_turn,
)
from backend.app.models import (
    InterviewAnswer,
    InterviewQuestion,
    InterviewSession,
    User,
)
from backend.app.voice.turn_processor import (
    LiveInterviewTurnProcessor,
    prompt_was_spoken,
)

Q1 = "Tell me about yourself."
Q2 = "Tell me about your Python project."
NO_FOLLOWUP = lambda *_: None


@pytest.fixture
def voice_db(tmp_path, monkeypatch) -> Generator[tuple[object, object, object], None, None]:
    """A started interview with two saved questions; voice code uses this database."""
    import backend.app.db.session as db_session_module

    engine = create_database_engine(f"sqlite:///{tmp_path / 'turns.db'}")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(db_session_module, "get_engine", lambda: engine)
    monkeypatch.setattr(engine_module, "_followup_decision", NO_FOLLOWUP)
    with SessionLocal(bind=engine) as session:
        owner = User(
            name="Test Candidate",
            email="turns-owner@example.test",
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
        session.add_all(
            [
                InterviewQuestion(
                    interview_id=interview.id,
                    question_text=text,
                    category=category,
                    difficulty="medium",
                    supporting_evidence=["Resume evidence"],
                    question_order=order,
                )
                for order, category, text in [(1, "introduction", Q1), (2, "resume_based", Q2)]
            ]
        )
        session.commit()
        next_question(session, interview_id=interview.id, user_id=owner.id)
        ids = (interview.id, owner.id)
    yield engine, *ids
    engine.dispose()


def _answers(engine, interview_id) -> list[tuple[str, str]]:
    """Saved answers as (question text, answer text), in question order."""
    with SessionLocal(bind=engine) as session:
        rows = session.execute(
            select(InterviewQuestion.question_text, InterviewAnswer.answer_text)
            .join(InterviewQuestion, InterviewAnswer.question_id == InterviewQuestion.id)
            .where(InterviewAnswer.interview_id == interview_id)
            .order_by(InterviewQuestion.question_order, InterviewAnswer.created_at)
        ).all()
    return [(question, answer) for question, answer in rows]


def _current_question(engine, interview_id, user_id) -> str | None:
    with SessionLocal(bind=engine) as session:
        state = get_live_state(session, interview_id=interview_id, user_id=user_id)
    return state.current_question.question_text if state.current_question else None


def _instruction(context: LLMContext) -> str:
    last = context.get_messages()[-1]
    # Turn-level instructions use the developer role (see AGENTS.md).
    assert last["role"] == "developer" and last["content"].startswith("A8_LIVE_INSTRUCTION:")
    return last["content"]


async def _wait_until(condition: Callable[[], bool], timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached in time")
        await asyncio.sleep(0.02)


def _run_in_pipeline(processor: LiveInterviewTurnProcessor, script) -> list:
    """Run ``script(send)`` against the processor in a real Pipecat pipeline.

    Returns the frames that reached the end of the pipeline.
    """
    received: asyncio.Queue = asyncio.Queue()

    async def main() -> None:
        source = QueuedFrameProcessor(queue=asyncio.Queue(), queue_direction=FrameDirection.UPSTREAM)
        sink = QueuedFrameProcessor(queue=received, queue_direction=FrameDirection.DOWNSTREAM)
        worker = PipelineWorker(Pipeline([source, processor, sink]), cancel_on_idle_timeout=False)
        started = asyncio.Event()

        @worker.event_handler("on_pipeline_started")
        async def _on_started(_worker, _frame) -> None:
            started.set()

        async def drive() -> None:
            await asyncio.wait_for(started.wait(), timeout=2)
            try:
                await script(worker.queue_frame)
            except BaseException as exc:  # noqa: BLE001 - reported after the pipeline stops
                failures.append(exc)
            # Always stop the pipeline, so a failing check fails the test
            # instead of leaving the runner waiting forever.
            await worker.queue_frame(EndFrame())

        runner = WorkerRunner(handle_sigint=False)
        await runner.add_workers(worker)
        await asyncio.gather(runner.run(), drive())

    failures: list[BaseException] = []
    asyncio.run(main())
    if failures:
        raise failures[0]
    frames = []
    while not received.empty():
        frames.append(received.get_nowait())
    return frames


def _saved(processor: LiveInterviewTurnProcessor) -> Callable[[], bool]:
    """True once the processor has finished saving its latest turn."""
    return lambda: processor._work is not None and processor._work.done()


def _processor(interview_id) -> LiveInterviewTurnProcessor:
    return LiveInterviewTurnProcessor(interview_id=interview_id, settings=Settings(_env_file=None))


# H1 -------------------------------------------------------------------------


def test_interruption_during_saving_keeps_instruction_and_answer_together(voice_db, monkeypatch) -> None:
    """The candidate keeps talking while their answer is being saved."""
    engine, interview_id, user_id = voice_db

    def slow_decision(*_args):
        time.sleep(0.4)  # A slow provider call: the interruption lands meanwhile.

    monkeypatch.setattr(engine_module, "_followup_decision", slow_decision)
    processor = _processor(interview_id)
    first = LLMContext([{"role": "user", "content": "I studied computer"}])
    second = LLMContext(
        [
            {"role": "user", "content": "I studied computer"},
            {"role": "user", "content": "science at university"},
        ]
    )

    async def script(send) -> None:
        await send(LLMContextFrame(first))
        await asyncio.sleep(0.1)
        await send(InterruptionFrame())
        # Saving finishes even though Pipecat cancelled the frame.
        await _wait_until(_saved(processor))
        await send(LLMContextFrame(second))

    frames = _run_in_pipeline(processor, script)

    forwarded = [frame for frame in frames if isinstance(frame, LLMContextFrame)]
    assert [frame.context for frame in forwarded] == [second]
    assert _instruction(second)
    assert processor.take_prompt_to_read() == Q2
    assert _answers(engine, interview_id) == [(Q1, "I studied computer science at university")]
    assert _current_question(engine, interview_id, user_id) == Q2


def test_speech_over_an_unheard_next_question_stays_with_the_previous_answer(voice_db) -> None:
    """The candidate barges in before the next question has been spoken."""
    engine, interview_id, user_id = voice_db
    processor = _processor(interview_id)
    first = LLMContext([{"role": "user", "content": "I am a backend developer"}])
    second = LLMContext(
        first.get_messages()
        + [
            {"role": "assistant", "content": "Thanks. Next,"},
            {"role": "user", "content": "who also enjoys testing"},
        ]
    )

    async def script(send) -> None:
        await send(LLMContextFrame(first))
        await _wait_until(_saved(processor))
        # The bot was cut off before it said the question.
        processor.assistant_turn_finished("Thanks. Next,", interrupted=True)
        await send(LLMContextFrame(second))
        await _wait_until(lambda: "testing" in _answers(engine, interview_id)[0][1])

    _run_in_pipeline(processor, script)

    assert _answers(engine, interview_id) == [(Q1, "I am a backend developer who also enjoys testing")]
    assert _current_question(engine, interview_id, user_id) == Q2
    assert _instruction(second)
    # Q2 is still unheard, so it is read out again after the next reply.
    assert processor.take_prompt_to_read() == Q2


def test_answer_after_the_next_question_was_heard_is_saved_for_that_question(voice_db) -> None:
    engine, interview_id, _user_id = voice_db
    processor = _processor(interview_id)
    first = LLMContext([{"role": "user", "content": "I am a backend developer"}])
    second = LLMContext(
        first.get_messages()
        + [
            {"role": "assistant", "content": f"Thanks. {Q2}"},
            {"role": "user", "content": "I built a Flask API"},
        ]
    )

    async def script(send) -> None:
        await send(LLMContextFrame(first))
        await _wait_until(_saved(processor))
        # Interrupted only after the whole question was spoken: it was heard.
        processor.assistant_turn_finished(f"Thanks. {Q2}", interrupted=True)
        await send(LLMContextFrame(second))
        await _wait_until(lambda: len(_answers(engine, interview_id)) == 2)

    _run_in_pipeline(processor, script)

    assert _answers(engine, interview_id) == [
        (Q1, "I am a backend developer"),
        (Q2, "I built a Flask API"),
    ]


def test_prompt_counts_as_heard_only_when_nearly_all_of_it_was_spoken() -> None:
    assert prompt_was_spoken(Q2, f"Great, thank you. {Q2}")
    assert not prompt_was_spoken(Q2, "Great, thank you. Tell me")
    assert not prompt_was_spoken(None, "anything")


# H2 -------------------------------------------------------------------------


def test_same_short_answer_on_separate_turns_is_saved_and_interview_advances(voice_db) -> None:
    engine, interview_id, user_id = voice_db
    ask_again = lambda *_: "Could you give one example?"
    with SessionLocal(bind=engine) as session:
        for _turn in range(3):
            process_candidate_turn(
                session,
                interview_id=interview_id,
                user_id=user_id,
                transcript="I don't know",
                settings=Settings(_env_file=None),
                followup_decider=ask_again,
            )
    # Two follow-ups, then the third identical answer moves to the next question.
    assert _answers(engine, interview_id) == [(Q1, "I don't know")] * 3
    assert _current_question(engine, interview_id, user_id) == Q2


def test_voice_turns_with_identical_words_are_both_saved(voice_db) -> None:
    engine, interview_id, user_id = voice_db
    processor = _processor(interview_id)
    first = LLMContext([{"role": "user", "content": "I don't know"}])
    second = LLMContext(
        first.get_messages()
        + [
            {"role": "assistant", "content": f"No problem. {Q2}"},
            {"role": "user", "content": "I don't know"},
        ]
    )

    async def script(send) -> None:
        await send(InterimTranscriptionFrame("I don't", "test", "0"))
        await send(LLMContextFrame(first))
        # The same frame delivered twice is one turn, not two.
        await send(LLMContextFrame(first))
        await _wait_until(_saved(processor))
        processor.assistant_turn_finished(f"No problem. {Q2}", interrupted=False)
        await send(LLMContextFrame(second))
        await _wait_until(lambda: len(_answers(engine, interview_id)) == 2)

    _run_in_pipeline(processor, script)

    assert _answers(engine, interview_id) == [(Q1, "I don't know"), (Q2, "I don't know")]
    assert _current_question(engine, interview_id, user_id) == "What questions do you have for me about the role or interview?"


def test_replayed_turn_event_is_saved_once(voice_db) -> None:
    engine, interview_id, user_id = voice_db
    with SessionLocal(bind=engine) as session:
        for _replay in range(2):
            process_candidate_turn(
                session,
                interview_id=interview_id,
                user_id=user_id,
                transcript="I don't know",
                settings=Settings(_env_file=None),
                followup_decider=lambda *_: "Could you give one example?",
                turn_id="voice-session:1",
            )
    assert len(_answers(engine, interview_id)) == 1


# H3 -------------------------------------------------------------------------


def test_candidate_question_gets_an_answer_instruction_before_closing(voice_db) -> None:
    engine, interview_id, user_id = voice_db
    settings = Settings(_env_file=None)
    with SessionLocal(bind=engine) as session:
        for answer in ("Answer one", "Answer two"):
            process_candidate_turn(
                session,
                interview_id=interview_id,
                user_id=user_id,
                transcript=answer,
                settings=settings,
                followup_decider=NO_FOLLOWUP,
            )
        assert get_live_state(session, interview_id=interview_id, user_id=user_id).stage == "candidate_questions"

        state, instruction = process_candidate_turn(
            session,
            interview_id=interview_id,
            user_id=user_id,
            transcript="What does the team work on day to day?",
            settings=settings,
        )
        assert state.stage == "closing"
        assert instruction == CANDIDATE_QUESTION_INSTRUCTION
        assert "answer briefly" in instruction and "job description" in instruction

        # Anything said during the closing still gets a reply, never a bare keyword.
        _state, closing_reply = process_candidate_turn(
            session,
            interview_id=interview_id,
            user_id=user_id,
            transcript="Thank you",
            settings=settings,
        )
        assert closing_reply == CLOSING_REPLY_INSTRUCTION

    # Candidate questions are conversation, not answers to saved questions.
    assert len(_answers(engine, interview_id)) == 2
    complete_voice_interview(interview_id)
    with SessionLocal(bind=engine) as session:
        assert get_live_state(session, interview_id=interview_id, user_id=user_id).status == "completed"
