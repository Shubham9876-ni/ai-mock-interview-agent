"""Regression tests for the 16 December live-interview reliability problems.

Turn detection runs through Pipecat's real user aggregator and its real
turn-stop strategy inside a pipeline. Only the Smart Turn model's verdict is
scripted (complete or not), and VAD and transcript frames are pushed as the
transport and Deepgram push them. No provider is called and the database is a
temporary SQLite file.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable

import pytest
from loguru import logger
from pipecat.audio.turn.base_turn_analyzer import (
    BaseTurnAnalyzer,
    BaseTurnParams,
    EndOfTurnState,
)
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    EndFrame,
    Frame,
    InterimTranscriptionFrame,
    LLMContextFrame,
    STTMetadataFrame,
    TranscriptionFrame,
    VADUserStartedSpeakingFrame,
    VADUserStoppedSpeakingFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
    UserTurnMessageAddedMessage,
    UserTurnStoppedMessage,
)
from pipecat.processors.frame_processor import FrameDirection
from pipecat.tests.utils import QueuedFrameProcessor, run_test
from pipecat.turns.user_stop.turn_analyzer_user_turn_stop_strategy import (
    TurnAnalyzerUserTurnStopStrategy,
)
from pipecat.turns.user_turn_strategies import UserTurnStrategies
from pipecat.workers.runner import WorkerRunner
from tests.test_a8_turn_reliability import Q1, Q2, _answers, _current_question

from backend.app.core.config import Settings
from backend.app.interview import engine as engine_module
from backend.app.interview.engine import (
    is_skip_request,
    low_latency_reasoning_effort,
    process_candidate_turn,
)
from backend.app.voice import pipeline as pipeline_module
from backend.app.voice.context import (
    PreparedQuestion,
    VoiceInterviewContext,
    build_interviewer_instruction,
)
from backend.app.voice.timing import VoiceTurnTimeline
from backend.app.voice.turn_processor import (
    INSTRUCTION_PREFIX,
    MAX_HISTORY_MESSAGES,
    LiveInterviewTurnProcessor,
    apply_instruction,
    trim_history,
)
from tests import test_a8_turn_reliability as a8

# The A8 fixture: a started interview with saved questions Q1 and Q2.
voice_db = a8.voice_db

SETTINGS = Settings(_env_file=None)
DEEPGRAM_P99 = 0.35  # Pipecat 1.18's built-in Deepgram TTFS p99 figure.
STAMP = "2026-12-16T00:00:00"


class ScriptedSmartTurn(BaseTurnAnalyzer):
    """Stands in for the Smart Turn model: returns the scripted verdicts in order."""

    def __init__(self, verdicts: list[EndOfTurnState]) -> None:
        super().__init__(sample_rate=16000)
        self._verdicts = list(verdicts)

    @property
    def speech_triggered(self) -> bool:
        return False

    @property
    def params(self) -> BaseTurnParams:
        return BaseTurnParams()

    def append_audio(self, buffer: bytes, is_speech: bool) -> EndOfTurnState:
        return EndOfTurnState.INCOMPLETE

    async def analyze_end_of_turn(self):
        verdict = self._verdicts.pop(0) if self._verdicts else EndOfTurnState.COMPLETE
        return verdict, None

    def clear(self) -> None:
        pass


class _ErrorLog:
    """Collect ERROR log lines (for example uncaught event-handler exceptions)."""

    def __enter__(self) -> list[str]:
        self.lines: list[str] = []
        self._sink = logger.add(lambda message: self.lines.append(str(message)), level="ERROR")
        return self.lines

    def __exit__(self, *_exc) -> None:
        logger.remove(self._sink)


def _said(text: str, *, finalized: bool = False) -> TranscriptionFrame:
    return TranscriptionFrame(text, "candidate", STAMP, finalized=finalized)


def _vad_stop(stop_secs: float) -> VADUserStoppedSpeakingFrame:
    return VADUserStoppedSpeakingFrame(stop_secs=stop_secs, timestamp=time.time())


def _run_turns(
    verdicts: list[EndOfTurnState],
    script: Callable[[Callable[[Frame], Awaitable[None]]], Awaitable[None]],
    *,
    processor: LiveInterviewTurnProcessor | None = None,
    timeline: VoiceTurnTimeline | None = None,
    app_stop: bool = False,
) -> dict:
    """Run frames through the real user aggregator (and optionally the turn processor).

    ``app_stop`` uses the app's own end-of-answer rule (a silence wait). Otherwise
    a scripted Smart Turn verdict ends turns at once, which keeps tests of the
    turn processor fast.
    """
    result: dict = {"stopped": [], "stop_times": [], "started": 0, "context_frames": []}

    async def main() -> None:
        context = LLMContext()
        user_aggregator, _assistant = LLMContextAggregatorPair(
            context,
            user_params=LLMUserAggregatorParams(
                user_turn_strategies=UserTurnStrategies(
                    start=pipeline_module.user_turn_strategies(SETTINGS).start,
                    stop=(
                        pipeline_module.user_turn_strategies(SETTINGS).stop
                        if app_stop
                        else [TurnAnalyzerUserTurnStopStrategy(turn_analyzer=ScriptedSmartTurn(verdicts))]
                    ),
                )
            ),
        )
        pipeline_module.register_user_turn_handlers(user_aggregator, timeline or VoiceTurnTimeline())

        @user_aggregator.event_handler("on_user_turn_stopped")
        async def record_stop(_aggregator, _strategy, message) -> None:
            result["stopped"].append(message.content)
            result["stop_times"].append(time.monotonic())

        @user_aggregator.event_handler("on_user_turn_started")
        async def record_start(_aggregator, _strategy) -> None:
            result["started"] += 1

        received: asyncio.Queue = asyncio.Queue()
        source = QueuedFrameProcessor(queue=asyncio.Queue(), queue_direction=FrameDirection.UPSTREAM)
        sink = QueuedFrameProcessor(queue=received, queue_direction=FrameDirection.DOWNSTREAM)
        stages = [source, user_aggregator, *([processor] if processor else []), sink]
        worker = PipelineWorker(Pipeline(stages), cancel_on_idle_timeout=False)
        started = asyncio.Event()

        @worker.event_handler("on_pipeline_started")
        async def _on_started(_worker, _frame) -> None:
            started.set()

        async def send(frame: Frame) -> None:
            await worker.queue_frame(frame)
            await asyncio.sleep(0.03)

        async def drive() -> None:
            failure: BaseException | None = None
            await started.wait()
            try:
                await send(STTMetadataFrame(service_name="deepgram", ttfs_p99_latency=DEEPGRAM_P99))
                await script(send)
                await asyncio.sleep(0.5)
            except BaseException as exc:  # noqa: BLE001 - re-raised after shutdown
                failure = exc
            finally:
                await worker.queue_frame(EndFrame())
            if failure is not None:
                raise failure

        runner = WorkerRunner(handle_sigint=False)
        await runner.add_workers(worker)
        await asyncio.gather(runner.run(), drive())
        while not received.empty():
            frame = received.get_nowait()
            if isinstance(frame, LLMContextFrame):
                result["context_frames"].append(frame)
        result["context"] = context

    asyncio.run(main())
    return result


COMPLETE = EndOfTurnState.COMPLETE
INCOMPLETE = EndOfTurnState.INCOMPLETE


# --- 1. The on_user_turn_stopped signature ------------------------------------


def test_turn_handlers_accept_the_arguments_pipecat_passes() -> None:
    context = LLMContext()
    user_aggregator, _assistant = LLMContextAggregatorPair(context)
    timeline = VoiceTurnTimeline()
    pipeline_module.register_user_turn_handlers(user_aggregator, timeline)

    async def fire() -> None:
        # Exactly the calls Pipecat 1.18 makes when a user turn ends.
        await user_aggregator._call_event_handler(
            "on_user_turn_message_added",
            UserTurnMessageAddedMessage(content="I built a dashboard", timestamp=STAMP),
        )
        await user_aggregator._call_event_handler(
            "on_user_turn_stopped",
            object(),
            UserTurnStoppedMessage(content="I built a dashboard", timestamp=STAMP),
        )
        await asyncio.sleep(0.05)

    with _ErrorLog() as errors:
        asyncio.run(fire())

    assert errors == []
    assert timeline.turn_id == "t1"


def test_completed_turn_reaches_the_turn_processor_and_delivers_the_next_instruction(
    voice_db,
) -> None:
    engine, interview_id, user_id = voice_db
    timeline = VoiceTurnTimeline()
    processor = LiveInterviewTurnProcessor(
        interview_id=interview_id, settings=SETTINGS, timeline=timeline
    )

    async def answer(send) -> None:
        await send(VADUserStartedSpeakingFrame(start_secs=0.2))
        await send(_said("I studied computing and enjoy data work", finalized=True))
        await send(_vad_stop(0.2))

    with _ErrorLog() as errors:
        result = _run_turns([COMPLETE], answer, processor=processor, timeline=timeline)

    assert not [line for line in errors if "on_user_turn" in line]
    assert result["stopped"] == ["I studied computing and enjoy data work"]
    assert _answers(engine, interview_id) == [(Q1, "I studied computing and enjoy data work")]
    assert _current_question(engine, interview_id, user_id) == Q2
    last = result["context"].get_messages()[-1]
    assert last["role"] == "developer"
    assert last["content"].startswith(INSTRUCTION_PREFIX)
    # The LLM only acknowledges; the saved question is read out word for word.
    assert Q2 not in last["content"]
    assert processor.take_prompt_to_read() == Q2
    assert timeline.turn_id == "t1"


def test_turn_without_any_transcript_leaves_the_interview_unchanged(voice_db) -> None:
    engine, interview_id, user_id = voice_db
    processor = LiveInterviewTurnProcessor(interview_id=interview_id, settings=SETTINGS)

    async def noise_only(send) -> None:
        await send(VADUserStartedSpeakingFrame(start_secs=0.2))
        await send(_vad_stop(0.2))

    result = _run_turns([COMPLETE], noise_only, processor=processor)

    assert result["stopped"] == []
    assert _answers(engine, interview_id) == []
    assert _current_question(engine, interview_id, user_id) == Q1


def test_words_flushed_at_session_end_are_saved_once_and_state_stays_consistent(
    voice_db,
) -> None:
    """Pipecat keeps an unfinished turn's words when the session ends."""
    engine, interview_id, user_id = voice_db
    processor = LiveInterviewTurnProcessor(interview_id=interview_id, settings=SETTINGS)

    async def cut_off(send) -> None:
        await send(VADUserStartedSpeakingFrame(start_secs=0.2))
        await send(_said("I was about to"))
        await send(_vad_stop(0.2))  # Smart Turn: not finished yet.

    _run_turns([INCOMPLETE], cut_off, processor=processor)

    # Saved exactly once against the question the candidate was answering. The
    # next question is asked when the interview resumes.
    assert _answers(engine, interview_id) == [(Q1, "I was about to")]
    assert _current_question(engine, interview_id, user_id) == Q2


def test_turn_id_is_shared_whichever_side_reports_the_turn_first() -> None:
    timeline = VoiceTurnTimeline()
    assert timeline.turn_received() == "t1"
    assert timeline.transcript_added() == "t1"
    assert timeline.transcript_added() == "t2"
    assert timeline.turn_received() == "t2"
    assert timeline.turn_received() == "t3"


# --- 4. Endpointing: the interviewer waits for 2 seconds of silence ----------

SILENCE = SETTINGS.voice_turn_silence_secs


def test_pause_shorter_than_the_silence_wait_keeps_one_answer() -> None:
    async def pause_then_finish(send) -> None:
        await send(VADUserStartedSpeakingFrame(start_secs=0.2))
        await send(_said("I built a dashboard"))
        await send(_vad_stop(SETTINGS.voice_vad_stop_secs))
        await asyncio.sleep(SILENCE - 0.8)  # a thinking pause
        await send(VADUserStartedSpeakingFrame(start_secs=0.2))
        await send(_said("for the sales team", finalized=True))
        await send(_vad_stop(SETTINGS.voice_vad_stop_secs))
        await asyncio.sleep(SILENCE + 0.3)

    result = _run_turns([], pause_then_finish, app_stop=True)

    assert result["stopped"] == ["I built a dashboard for the sales team"]


def test_answer_ends_only_after_the_full_silence_wait() -> None:
    marks: dict[str, float] = {}

    async def finish(send) -> None:
        await send(VADUserStartedSpeakingFrame(start_secs=0.2))
        await send(_said("I used Python and SQL", finalized=True))
        # VAD reports the stop voice_vad_stop_secs after speech actually ended.
        marks["speech_end"] = time.monotonic() - SETTINGS.voice_vad_stop_secs
        await send(_vad_stop(SETTINGS.voice_vad_stop_secs))
        await asyncio.sleep(SILENCE + 0.4)

    result = _run_turns([], finish, app_stop=True)

    assert result["stopped"] == ["I used Python and SQL"]
    silence = result["stop_times"][0] - marks["speech_end"]
    assert SILENCE - 0.05 <= silence < SILENCE + 0.4


def test_long_answer_with_several_pauses_stays_one_turn() -> None:
    parts = [
        "First I collected the requirements",
        "then I designed the schema",
        "after that I wrote the API",
        "and finally I added tests",
    ]

    async def long_answer(send) -> None:
        for index, part in enumerate(parts):
            await send(VADUserStartedSpeakingFrame(start_secs=0.2))
            await send(_said(part, finalized=index == len(parts) - 1))
            await send(_vad_stop(SETTINGS.voice_vad_stop_secs))
            await asyncio.sleep(0.6)
        await asyncio.sleep(SILENCE)

    result = _run_turns([], long_answer, app_stop=True)

    assert result["stopped"] == [" ".join(parts)]


def test_late_final_transcript_is_kept_in_the_same_answer() -> None:
    async def late_tail(send) -> None:
        await send(VADUserStartedSpeakingFrame(start_secs=0.2))
        await send(_said("I built a dashboard"))
        await send(_vad_stop(SETTINGS.voice_vad_stop_secs))
        await asyncio.sleep(0.3)  # Deepgram's finalized tail arrives later.
        await send(_said("for sales", finalized=True))
        await asyncio.sleep(SILENCE)

    result = _run_turns([], late_tail, app_stop=True)

    assert result["stopped"] == ["I built a dashboard for sales"]


def test_silence_wait_is_two_seconds_including_the_vad_delay() -> None:
    strategy = pipeline_module.user_turn_strategies(SETTINGS).stop[0]

    assert SETTINGS.voice_turn_silence_secs == 2.0
    assert strategy._user_speech_timeout + SETTINGS.voice_vad_stop_secs == pytest.approx(2.0)


def test_configured_vad_stop_leaves_time_for_the_final_transcript() -> None:
    assert SETTINGS.voice_vad_stop_secs < DEEPGRAM_P99


# --- 3. Barge-in: short noises do not interrupt, real speech does --------------


def test_backchannel_while_the_bot_speaks_does_not_start_a_turn() -> None:
    async def backchannel(send) -> None:
        await send(BotStartedSpeakingFrame())
        await send(VADUserStartedSpeakingFrame(start_secs=0.2))
        await send(InterimTranscriptionFrame("yes", "candidate", STAMP))
        await send(_said("yes"))
        await send(_vad_stop(0.2))

    result = _run_turns([COMPLETE], backchannel)

    assert result["started"] == 0
    assert result["stopped"] == []


def test_candidate_can_still_interrupt_the_bot_on_purpose() -> None:
    async def interrupt(send) -> None:
        await send(BotStartedSpeakingFrame())
        await send(VADUserStartedSpeakingFrame(start_secs=0.2))
        await send(InterimTranscriptionFrame("sorry can you repeat", "candidate", STAMP))
        await send(BotStoppedSpeakingFrame())
        await send(_said("sorry can you repeat that", finalized=True))
        await send(_vad_stop(0.2))

    result = _run_turns([COMPLETE], interrupt)

    assert result["started"] == 1
    assert result["stopped"] == ["sorry can you repeat that"]


def test_one_word_starts_a_turn_when_the_bot_is_silent() -> None:
    async def short_answer(send) -> None:
        await send(VADUserStartedSpeakingFrame(start_secs=0.2))
        await send(_said("Yes", finalized=True))
        await send(_vad_stop(0.2))

    result = _run_turns([COMPLETE], short_answer)

    assert result["stopped"] == ["Yes"]


# --- 3. Sequencing: skip requests, unheard follow-ups, stale context -----------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Next question, please.", True),
        ("Yes. Next question.", True),
        ("Can we move on to the next one?", True),
        ("Skip this one", True),
        ("I would skip the cache and query the database directly for consistency", False),
        ("I designed the next version of our question bank service", False),
        ("", False),
    ],
)
def test_skip_requests_are_recognised_conservatively(text, expected) -> None:
    assert is_skip_request(text) is expected


def test_skip_request_moves_on_without_a_followup_call(voice_db) -> None:
    from backend.app.db.session import SessionLocal

    engine, interview_id, user_id = voice_db
    calls = []
    with SessionLocal(bind=engine) as session:
        state, instruction = process_candidate_turn(
            session,
            interview_id=interview_id,
            user_id=user_id,
            transcript="Next question, please.",
            settings=SETTINGS,
            followup_decider=lambda *args: calls.append(args) or "A follow-up?",
        )

    assert calls == []
    assert state.current_question is not None and state.current_question.question_text == Q2
    assert instruction == engine_module.ACKNOWLEDGE_ONLY_INSTRUCTION
    assert _answers(engine, interview_id) == [(Q1, "Next question, please.")]


def _context_with_user_turn(context: LLMContext, text: str) -> LLMContext:
    context.add_message({"role": "user", "content": text})
    return context


async def _process(processor: LiveInterviewTurnProcessor, context: LLMContext) -> None:
    """Hand one context frame to the processor, as the user aggregator does."""
    await processor._handle_context(context)
    if processor._work is not None:
        await processor._work


def _direct_processor(interview_id) -> LiveInterviewTurnProcessor:
    processor = LiveInterviewTurnProcessor(interview_id=interview_id, settings=SETTINGS)
    # Outside a pipeline, run the saving task with plain asyncio.
    processor.create_task = lambda coroutine, _name=None: asyncio.ensure_future(coroutine)
    return processor


def test_next_question_over_an_unheard_followup_moves_on(voice_db, monkeypatch) -> None:
    engine, interview_id, user_id = voice_db
    monkeypatch.setattr(engine_module, "_followup_decision", lambda *_: "Which tools did you use?")
    processor = _direct_processor(interview_id)
    context = LLMContext()

    async def scenario() -> None:
        await _process(processor, _context_with_user_turn(context, "I studied computing"))
        # The bot's follow-up was cut off before the candidate heard it.
        processor.assistant_turn_finished("Thanks. Which", interrupted=True)
        await _process(processor, _context_with_user_turn(context, "Next question, please."))

    asyncio.run(scenario())

    assert _current_question(engine, interview_id, user_id) == Q2
    assert _answers(engine, interview_id) == [(Q1, "I studied computing Next question, please.")]
    assert processor.take_prompt_to_read() == Q2


def test_next_question_over_an_unheard_main_question_does_not_skip_it(voice_db) -> None:
    engine, interview_id, user_id = voice_db
    processor = _direct_processor(interview_id)
    context = LLMContext()

    async def scenario() -> None:
        await _process(processor, _context_with_user_turn(context, "I studied computing"))
        # Q2 itself was cut off: the candidate never heard it, so it is not skipped.
        processor.assistant_turn_finished("Thanks. Tell me", interrupted=True)
        await _process(processor, _context_with_user_turn(context, "Next question, please."))

    asyncio.run(scenario())

    assert _current_question(engine, interview_id, user_id) == Q2
    assert _answers(engine, interview_id) == [(Q1, "I studied computing Next question, please.")]


def test_context_keeps_recent_history_and_one_current_instruction(voice_db) -> None:
    engine, interview_id, _user_id = voice_db
    processor = _direct_processor(interview_id)
    context = LLMContext()
    apply_instruction(context, "Begin the interview and ask: " + Q1)

    async def scenario() -> None:
        await _process(processor, _context_with_user_turn(context, "I studied computing"))
        processor.assistant_turn_finished("Thanks. " + Q2, interrupted=False)
        for index in range(4):
            context.add_message({"role": "assistant", "content": f"Reply {index}"})
            await _process(processor, _context_with_user_turn(context, "Same words"))
            processor.assistant_turn_finished("ok", interrupted=False)

    asyncio.run(scenario())

    messages = context.get_messages()
    conversation = [m for m in messages if m["role"] in {"user", "assistant"}]
    instructions = [m for m in messages if m["content"].startswith(INSTRUCTION_PREFIX)]
    assert len(conversation) <= MAX_HISTORY_MESSAGES
    assert len(instructions) == 1 and messages[-1] is instructions[0]
    assert "Begin the interview" not in instructions[0]["content"]
    # Repeated words on later turns are still separate turns, even after trimming.
    assert len(_answers(engine, interview_id)) >= 2


def test_trim_history_reports_removed_user_messages() -> None:
    context = LLMContext()
    for index in range(5):
        context.add_message({"role": "user", "content": f"answer {index}"})
        context.add_message({"role": "assistant", "content": f"reply {index}"})

    removed = trim_history(context, max_messages=4)

    assert removed == 3
    assert [m["content"] for m in context.get_messages()] == [
        "answer 3",
        "reply 3",
        "answer 4",
        "reply 4",
    ]


def test_question_change_is_reported_once_for_the_browser(voice_db) -> None:
    _engine, interview_id, _user_id = voice_db
    processor = _direct_processor(interview_id)

    asyncio.run(_process(processor, _context_with_user_turn(LLMContext(), "I studied computing")))

    assert processor.take_question_changed() == {"followup_count": 0, "followup_prompt": None}
    assert processor.take_question_changed() is None


def test_followup_text_is_sent_to_the_browser(voice_db, monkeypatch) -> None:
    """Follow-ups are not saved questions, so their text goes with the update."""
    _engine, interview_id, _user_id = voice_db
    monkeypatch.setattr(engine_module, "_followup_decision", lambda *_: "Which tools did you use?")
    processor = _direct_processor(interview_id)

    asyncio.run(_process(processor, _context_with_user_turn(LLMContext(), "I studied computing")))

    assert processor.take_question_changed() == {
        "followup_count": 1,
        "followup_prompt": "Which tools did you use?",
    }


# --- 2. Groq request settings and prompt size ----------------------------------


def test_interviewer_uses_low_reasoning_and_bounded_output_on_gpt_oss() -> None:
    settings = pipeline_module.interviewer_llm_settings(
        Settings(_env_file=None, groq_model="openai/gpt-oss-20b"), "system"
    )

    assert settings.reasoning_effort == "low"
    assert settings.max_completion_tokens == pipeline_module.LLM_MAX_COMPLETION_TOKENS
    assert low_latency_reasoning_effort("llama-3.3-70b-versatile") is None


def test_groq_client_has_bounded_retries_and_timeout() -> None:
    llm = pipeline_module.InterviewGroqLLMService(
        api_key="test-key",
        settings=pipeline_module.interviewer_llm_settings(SETTINGS, "system"),
    )

    assert llm._client.max_retries == pipeline_module.LLM_MAX_RETRIES
    assert llm._client.timeout == pipeline_module.LLM_REQUEST_TIMEOUT_SECONDS


def test_system_prompt_leaves_question_choice_to_the_engine() -> None:
    resume_text = "UNIQUE_RAW_RESUME_LINE about a weather pipeline"
    prompt = build_interviewer_instruction(
        VoiceInterviewContext(
            interview_id=None,  # type: ignore[arg-type]
            candidate_name="Ada",
            target_role="Data Engineer",
            job_description="Build data pipelines in Python.",
            resume_profile=None,
            resume_text=resume_text,
            questions=(PreparedQuestion("UNIQUE_SAVED_QUESTION?", "technical", ()),),
        )
    )

    assert "developer instruction" in prompt
    assert "Never choose, skip, reorder, or invent interview questions" in prompt
    assert "UNIQUE_SAVED_QUESTION" not in prompt
    assert "UNIQUE_RAW_RESUME_LINE" not in prompt
    assert "Build data pipelines in Python." in prompt


# --- 6. Timing logs ------------------------------------------------------------


def test_timeline_correlates_stages_without_transcript_text() -> None:
    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(str(message)), level="INFO")
    clock = iter([10.0, 10.0, 10.25, 20.0, 20.0])
    try:
        timeline = VoiceTurnTimeline(clock=lambda: next(clock))
        timeline.begin_turn()
        timeline.mark("groq_first_token")
        timeline.begin_turn()
    finally:
        logger.remove(sink)

    assert "turn=t1 stage=candidate_speech_end since_speech_end_ms=0" in lines[0]
    assert "turn=t1 stage=groq_first_token since_speech_end_ms=250" in lines[1]
    assert "turn=t2 stage=candidate_speech_end" in lines[2]


def test_bot_starting_to_speak_triggers_the_question_display_callback() -> None:
    calls: list[str] = []

    async def on_started() -> None:
        calls.append("started")

    processor = pipeline_module.VoiceTimingProcessor(VoiceTurnTimeline(), "tts", on_started)
    asyncio.run(
        run_test(
            processor,
            frames_to_send=[BotStartedSpeakingFrame(), BotStoppedSpeakingFrame()],
            expected_down_frames=[BotStartedSpeakingFrame, BotStoppedSpeakingFrame],
        )
    )

    assert calls == ["started"]


# --- The spoken question is the saved question --------------------------------


def _reader_output(processor: LiveInterviewTurnProcessor, frames: list[Frame]) -> list[Frame]:
    reader = pipeline_module.QuestionReader(processor)
    received: list[Frame] = []

    async def run() -> None:
        out, _up = await run_test(reader, frames_to_send=frames, expected_down_frames=None)
        received.extend(out)

    asyncio.run(run())
    return received


def test_saved_question_is_read_out_word_for_word_after_the_reply(voice_db) -> None:
    from pipecat.frames.frames import (
        LLMFullResponseEndFrame,
        LLMTextFrame,
        TTSSpeakFrame,
    )

    _engine, interview_id, _user_id = voice_db
    processor = _direct_processor(interview_id)
    asyncio.run(_process(processor, _context_with_user_turn(LLMContext(), "I studied computing")))

    frames = _reader_output(processor, [LLMTextFrame("Thanks, that is clear."), LLMFullResponseEndFrame()])

    spoken = [frame for frame in frames if isinstance(frame, TTSSpeakFrame)]
    assert [frame.text for frame in spoken] == [Q2]
    # After the acknowledgement, never before it.
    assert frames.index(spoken[0]) > next(
        index for index, frame in enumerate(frames) if isinstance(frame, LLMFullResponseEndFrame)
    )
    assert processor.take_prompt_to_read() is None  # read once


def test_interrupted_reply_does_not_read_out_the_question(voice_db) -> None:
    from pipecat.frames.frames import (
        InterruptionFrame,
        LLMFullResponseEndFrame,
        TTSSpeakFrame,
    )

    _engine, interview_id, _user_id = voice_db
    processor = _direct_processor(interview_id)
    asyncio.run(_process(processor, _context_with_user_turn(LLMContext(), "I studied computing")))

    frames = _reader_output(processor, [InterruptionFrame(), LLMFullResponseEndFrame()])

    assert not [frame for frame in frames if isinstance(frame, TTSSpeakFrame)]


def test_acknowledgement_alone_does_not_count_as_hearing_the_question(voice_db) -> None:
    engine, interview_id, user_id = voice_db
    processor = _direct_processor(interview_id)
    context = LLMContext()

    async def scenario() -> None:
        await _process(processor, _context_with_user_turn(context, "I studied computing"))
        # The acknowledgement finished, but the question turn was cut off.
        processor.assistant_turn_finished("Thanks, that is clear.", interrupted=False)
        processor.assistant_turn_finished("Tell me", interrupted=True)
        await _process(processor, _context_with_user_turn(context, "and data science"))

    asyncio.run(scenario())

    assert _answers(engine, interview_id) == [(Q1, "I studied computing and data science")]
    assert _current_question(engine, interview_id, user_id) == Q2
    assert processor.take_prompt_to_read() == Q2


def test_question_turn_spoken_in_full_counts_as_heard(voice_db) -> None:
    engine, interview_id, _user_id = voice_db
    processor = _direct_processor(interview_id)
    context = LLMContext()

    async def scenario() -> None:
        await _process(processor, _context_with_user_turn(context, "I studied computing"))
        processor.assistant_turn_finished("Thanks, that is clear.", interrupted=False)
        processor.assistant_turn_finished(Q2, interrupted=False)
        await _process(processor, _context_with_user_turn(context, "I built a Flask API"))

    asyncio.run(scenario())

    assert _answers(engine, interview_id) == [
        (Q1, "I studied computing"),
        (Q2, "I built a Flask API"),
    ]


def test_llm_timeout_drops_the_pending_question() -> None:
    processor = LiveInterviewTurnProcessor(interview_id=None, settings=SETTINGS)  # type: ignore[arg-type]
    processor.read_after_reply("Tell me about your Python project.")

    processor.discard_prompt_to_read()

    assert processor.take_prompt_to_read() is None


def test_opening_reads_the_first_saved_question(voice_db) -> None:
    _engine, interview_id, _user_id = voice_db

    opening = engine_module.initial_voice_instruction(interview_id)

    assert opening is not None and opening.prompt == Q1
    assert Q1 not in opening.instruction
