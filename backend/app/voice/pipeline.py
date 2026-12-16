"""Build a single interview-specific Pipecat cascade pipeline."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from backend.app.core.config import Settings
from backend.app.interview.engine import (
    complete_voice_interview,
    initial_voice_instruction,
    low_latency_reasoning_effort,
)
from backend.app.voice.context import (
    VoiceInterviewContext,
    build_interviewer_instruction,
)
from backend.app.voice.timing import VoiceTurnTimeline
from backend.app.voice.turn_processor import LiveInterviewTurnProcessor, apply_instruction
from loguru import logger
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    InterruptionFrame,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMRunFrame,
    LLMTextFrame,
    TTSAudioRawFrame,
    TTSSpeakFrame,
    TTSStoppedFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.cartesia.tts import CartesiaTTSService
from pipecat.services.deepgram.stt import DeepgramSTTService
from pipecat.services.groq.llm import GroqLLMService
from pipecat.transports.base_transport import TransportParams
from pipecat.transports.smallwebrtc.connection import SmallWebRTCConnection
from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport
from pipecat.turns.user_start.min_words_user_turn_start_strategy import (
    MinWordsUserTurnStartStrategy,
)
from pipecat.turns.user_stop.speech_timeout_user_turn_stop_strategy import (
    SpeechTimeoutUserTurnStopStrategy,
)
from pipecat.turns.user_turn_strategies import UserTurnStrategies
from pipecat.workers.runner import WorkerRunner

# The browser refreshes its question display when it receives this message.
QUESTION_CHANGED_MESSAGE = "interview_question_changed"
# Groq client limits. The SDK default (2 retries that wait out Groq's
# ``retry-after``, 600 s timeout) let one rate-limited turn stall for 20 s or
# more with no signal. One retry keeps a brief 429 recoverable.
LLM_MAX_RETRIES = 1
LLM_REQUEST_TIMEOUT_SECONDS = 20.0
# Room for low-effort reasoning plus a short spoken reply.
LLM_MAX_COMPLETION_TOKENS = 400
LLM_TIMEOUT_NOTICE = "Sorry, I lost the connection for a moment. Could you say that again?"


class InterviewGroqLLMService(GroqLLMService):
    """Groq service whose HTTP client has bounded retries and a request timeout."""

    def create_client(self, api_key=None, base_url=None, **kwargs):
        client = super().create_client(api_key=api_key, base_url=base_url, **kwargs)
        return client.with_options(
            max_retries=LLM_MAX_RETRIES, timeout=LLM_REQUEST_TIMEOUT_SECONDS
        )


def interviewer_llm_settings(settings: Settings, system_instruction: str) -> GroqLLMService.Settings:
    """Groq settings for short, low-latency spoken interviewer turns."""
    options: dict[str, Any] = {
        "model": settings.groq_model,
        "system_instruction": system_instruction,
        "max_completion_tokens": LLM_MAX_COMPLETION_TOKENS,
    }
    effort = low_latency_reasoning_effort(settings.groq_model)
    if effort:
        options["reasoning_effort"] = effort
    return GroqLLMService.Settings(**options)


def user_turn_strategies(settings: Settings) -> UserTurnStrategies:
    """When a candidate's turn starts and when it is finished.

    Start: Pipecat's default starts a user turn (and interrupts the bot) on any
    detected voice. While the bot speaks, that also fires on a "yes" or
    "mm-hm", on coughs, and on speaker echo. Here an interruption needs
    ``voice_interrupt_min_words`` transcribed words while the bot is speaking,
    and one word otherwise.

    Stop: an answer is finished only after ``voice_turn_silence_secs`` of
    silence (VAD's own stop delay included); speaking again restarts the wait.
    Smart Turn, Pipecat's default, could end a turn 0.2 s into a thinking
    pause, so the interviewer replied while the candidate was still answering.
    """
    user_speech_timeout = max(0.0, settings.voice_turn_silence_secs - settings.voice_vad_stop_secs)
    return UserTurnStrategies(
        start=[MinWordsUserTurnStartStrategy(min_words=settings.voice_interrupt_min_words)],
        stop=[SpeechTimeoutUserTurnStopStrategy(user_speech_timeout=user_speech_timeout)],
    )


def register_user_turn_handlers(user_aggregator, timeline: VoiceTurnTimeline) -> None:
    """Attach timing handlers to the user aggregator's turn events.

    Signatures follow Pipecat 1.18: ``on_user_turn_stopped`` is called with
    ``(aggregator, strategy, message)`` and ``on_user_turn_message_added`` with
    ``(aggregator, message)``. Only lengths are logged, never the text.
    """

    @user_aggregator.event_handler("on_user_turn_message_added")
    async def on_user_turn_message_added(_aggregator, _message) -> None:
        # Fired (as a task) when a turn's text is written to the context; it
        # runs before on_user_turn_stopped's task and only for turns with text.
        timeline.transcript_added()
        timeline.mark("final_transcript_added_to_context")

    @user_aggregator.event_handler("on_user_turn_stopped")
    async def on_user_turn_stopped(_aggregator, _strategy, message) -> None:
        words = len((message.content or "").split())
        timeline.mark("user_turn_stopped" if words else "empty_user_turn", words=words)


class VoiceTimingProcessor(FrameProcessor):
    """Log voice stage timings without logging transcript text or audio data."""

    def __init__(
        self,
        timeline: VoiceTurnTimeline,
        stage: str,
        on_bot_started_speaking: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        super().__init__()
        self._timeline = timeline
        self._stage = stage
        self._on_bot_started_speaking = on_bot_started_speaking
        self._audio_frames = 0
        self._interrupted = False

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        timeline = self._timeline
        if self._stage == "request" and isinstance(frame, LLMContextFrame):
            self._interrupted = False
            timeline.mark("groq_request_started")
        elif self._stage == "llm" and isinstance(frame, LLMTextFrame):
            timeline.mark("groq_first_token", once=True)
        elif self._stage == "llm" and isinstance(frame, LLMFullResponseEndFrame):
            timeline.mark("groq_request_completed")
        elif self._stage == "tts" and isinstance(frame, TTSAudioRawFrame):
            self._audio_frames += 1
            if self._audio_frames == 1:
                timeline.mark("first_tts_audio")
        elif self._stage == "tts" and isinstance(frame, TTSStoppedFrame):
            timeline.mark(
                "final_tts_audio_delivered",
                frames=self._audio_frames,
                interrupted=self._interrupted,
            )
            self._audio_frames = 0
        elif (
            self._stage == "tts"
            and isinstance(frame, BotStartedSpeakingFrame)
            and direction == FrameDirection.DOWNSTREAM
            and self._on_bot_started_speaking is not None
        ):
            await self._on_bot_started_speaking()
        if self._stage == "tts" and isinstance(frame, InterruptionFrame):
            self._interrupted = True
            timeline.mark("assistant_output_interrupted")
        await self.push_frame(frame, direction)


class QuestionReader(FrameProcessor):
    """Read the interview question out word for word after the LLM's reply.

    The LLM only acknowledges the answer. The saved question (or follow-up) is
    then spoken from its saved text, so the voice always matches the question
    on screen. Placed between the LLM and TTS.
    """

    def __init__(self, turn_processor: LiveInterviewTurnProcessor) -> None:
        super().__init__()
        self._turn_processor = turn_processor

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, InterruptionFrame):
            self._turn_processor.discard_prompt_to_read()
        await self.push_frame(frame, direction)
        if isinstance(frame, LLMFullResponseEndFrame) and direction == FrameDirection.DOWNSTREAM:
            prompt = self._turn_processor.take_prompt_to_read()
            if prompt:
                await self.push_frame(TTSSpeakFrame(prompt))


class VoiceProviderConfigurationError(RuntimeError):
    """Raised when an interview voice provider is missing required configuration."""


@dataclass
class PipelineRuntime:
    """Live resources for one SmallWebRTC interview connection."""

    transport: SmallWebRTCTransport
    runner: WorkerRunner
    worker: PipelineWorker
    task: Any


def _required_secret(settings: Settings, field: str, provider: str) -> str:
    secret = getattr(settings, field)
    if secret is None or not secret.get_secret_value().strip():
        raise VoiceProviderConfigurationError(f"{provider} voice configuration is unavailable")
    return secret.get_secret_value()


def validate_voice_provider_configuration(settings: Settings) -> None:
    """Fail before allocating a voice session if one of its services is unconfigured."""
    _required_secret(settings, "deepgram_api_key", "Deepgram")
    _required_secret(settings, "groq_api_key", "Groq")
    _required_secret(settings, "cartesia_api_key", "Cartesia")


async def start_interview_pipeline(
    *,
    connection: SmallWebRTCConnection,
    context: VoiceInterviewContext,
    settings: Settings,
    on_connected,
    on_disconnected,
) -> PipelineRuntime:
    """Construct and start the existing Deepgram → Groq → Cartesia voice flow."""
    validate_voice_provider_configuration(settings)
    deepgram_key = _required_secret(settings, "deepgram_api_key", "Deepgram")
    groq_key = _required_secret(settings, "groq_api_key", "Groq")
    cartesia_key = _required_secret(settings, "cartesia_api_key", "Cartesia")
    voice_id = settings.cartesia_voice_id or "86e30c1d-714b-4074-a1f2-1cb6b552fb49"

    transport = SmallWebRTCTransport(
        webrtc_connection=connection,
        params=TransportParams(audio_in_enabled=True, audio_out_enabled=True),
    )
    stt = DeepgramSTTService(
        api_key=deepgram_key,
        settings=DeepgramSTTService.Settings(
            endpointing=settings.voice_endpointing_ms,
            utterance_end_ms=max(1000, settings.voice_endpointing_ms),
            interim_results=True,
        ),
    )
    tts = CartesiaTTSService(
        api_key=cartesia_key,
        settings=CartesiaTTSService.Settings(voice=voice_id),
    )
    llm = InterviewGroqLLMService(
        api_key=groq_key,
        base_url="https://api.groq.com/openai/v1",
        settings=interviewer_llm_settings(settings, build_interviewer_instruction(context)),
    )
    llm_context = LLMContext()
    # Pipecat's Smart Turn decides when an answer is finished; VAD only marks
    # silence. stop_secs is kept at Pipecat's recommended 0.2 s, which its
    # built-in Deepgram latency figure assumes. The old 0.6 s delayed every
    # Deepgram finalize by 0.4 s and left no wait for the final transcript.
    vad_analyzer = await asyncio.to_thread(
        SileroVADAnalyzer,
        params=VADParams(stop_secs=settings.voice_vad_stop_secs),
    )
    timeline = VoiceTurnTimeline()
    user_aggregator, assistant_aggregator = LLMContextAggregatorPair(
        llm_context,
        user_params=LLMUserAggregatorParams(
            vad_analyzer=vad_analyzer,
            user_turn_strategies=user_turn_strategies(settings),
        ),
    )
    turn_processor = LiveInterviewTurnProcessor(
        interview_id=context.interview_id, settings=settings, timeline=timeline
    )
    worker_ref: dict[str, PipelineWorker] = {}

    async def notify_question_changed() -> None:
        # Sent when the bot starts speaking a reply that carries a new
        # question, so the browser shows it as it is spoken. The browser then
        # reads the confirmed state from the API; nothing here is optimistic.
        update = turn_processor.take_question_changed()
        if update is None:
            return
        timeline.mark("question_delivery_started")
        await worker_ref["worker"].rtvi.send_server_message(
            {"type": QUESTION_CHANGED_MESSAGE, "turn_id": timeline.turn_id, **update}
        )

    pipeline = Pipeline(
        [
            transport.input(),
            stt,
            user_aggregator,
            turn_processor,
            VoiceTimingProcessor(timeline, "request"),
            llm,
            VoiceTimingProcessor(timeline, "llm"),
            QuestionReader(turn_processor),
            tts,
            transport.output(),
            VoiceTimingProcessor(timeline, "tts", notify_question_changed),
            assistant_aggregator,
        ]
    )
    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(enable_metrics=True, enable_usage_metrics=True),
        observers=[],
    )
    worker_ref["worker"] = worker
    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)

    register_user_turn_handlers(user_aggregator, timeline)

    @llm.event_handler("on_completion_timeout")
    async def on_completion_timeout(_service) -> None:
        # The candidate would otherwise hear nothing. Their next words are
        # added to the same answer (the reply was not heard), and the bot then
        # retries the same instruction.
        timeline.mark("groq_request_timed_out")
        # "Could you say that again?" must not be followed by a new question.
        turn_processor.discard_prompt_to_read()
        await worker.queue_frames([TTSSpeakFrame(LLM_TIMEOUT_NOTICE)])

    @worker.rtvi.event_handler("on_client_ready")
    async def on_client_ready(rtvi) -> None:
        opening = await asyncio.to_thread(initial_voice_instruction, context.interview_id)
        # The opening uses the live-instruction slot, so the first saved
        # answer's instruction replaces it instead of leaving it in context.
        apply_instruction(
            llm_context,
            opening.instruction
            if opening
            else "Begin the prepared mock interview now and ask one saved question at a time.",
        )
        turn_processor.read_after_reply(opening.prompt if opening else None)
        turn_processor.mark_question_changed()
        timeline.mark("opening_instruction_ready")
        await worker.queue_frames([LLMRunFrame()])

    @assistant_aggregator.event_handler("on_assistant_turn_stopped")
    async def on_assistant_turn_stopped(_aggregator, message) -> None:
        # Tells the turn processor whether its last reply was actually heard.
        turn_processor.assistant_turn_finished(message.content or "", message.interrupted)
        if message.interrupted:
            return
        await asyncio.to_thread(complete_voice_interview, context.interview_id)

    @transport.event_handler("on_client_connected")
    async def on_transport_connected(_transport, _client) -> None:
        await on_connected()

    @transport.event_handler("on_client_disconnected")
    async def on_transport_disconnected(_transport, _client) -> None:
        logger.info("Interview WebRTC client disconnected")
        await on_disconnected()
        await runner.cancel()

    async def run() -> None:
        try:
            await runner.run()
        finally:
            await on_disconnected()

    task = asyncio.create_task(run(), name=f"pipecat-interview-{context.interview_id}")

    def report_failure(completed_task: asyncio.Task) -> None:
        if not completed_task.cancelled() and completed_task.exception() is not None:
            logger.error("Interview voice worker stopped unexpectedly")

    task.add_done_callback(report_failure)
    return PipelineRuntime(transport=transport, runner=runner, worker=worker, task=task)
