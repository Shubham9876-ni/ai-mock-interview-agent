"""Build a single interview-specific Pipecat cascade pipeline."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any

from backend.app.core.config import Settings
from backend.app.interview.engine import (
    complete_voice_interview,
    initial_voice_instruction,
)
from backend.app.voice.context import (
    VoiceInterviewContext,
    build_interviewer_instruction,
)
from backend.app.voice.turn_processor import LiveInterviewTurnProcessor
from loguru import logger
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.frames.frames import (
    InterruptionFrame,
    LLMContextFrame,
    LLMFullResponseEndFrame,
    LLMRunFrame,
    LLMTextFrame,
    TTSAudioRawFrame,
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
from pipecat.workers.runner import WorkerRunner


class VoiceTimingProcessor(FrameProcessor):
    """Log voice stage timings without logging transcript text or audio data."""

    def __init__(self, timing: dict[str, float], stage: str) -> None:
        super().__init__()
        self._timing = timing
        self._stage = stage
        self._audio_frames = 0
        self._interrupted = False

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        now = time.perf_counter()
        if self._stage == "request" and isinstance(frame, LLMContextFrame):
            self._timing["groq_request_started"] = now
            self._timing.pop("first_llm_token", None)
            self._interrupted = False
            logger.info("voice_timing groq_request_started")
        elif self._stage == "llm" and isinstance(frame, LLMTextFrame):
            if "first_llm_token" not in self._timing:
                self._timing["first_llm_token"] = now
                started = self._timing.get("groq_request_started")
                logger.info(
                    "voice_timing first_llm_token latency_ms={}",
                    round((now - started) * 1000) if started else None,
                )
        elif self._stage == "llm" and isinstance(frame, LLMFullResponseEndFrame):
            started = self._timing.pop("groq_request_started", None)
            logger.info(
                "voice_timing llm_response_completed latency_ms={}",
                round((now - started) * 1000) if started else None,
            )
        elif self._stage == "tts" and isinstance(frame, TTSAudioRawFrame):
            self._audio_frames += 1
            if self._audio_frames == 1:
                first_token = self._timing.get("first_llm_token")
                logger.info(
                    "voice_timing first_tts_audio latency_ms={}",
                    round((now - first_token) * 1000) if first_token else None,
                )
        elif self._stage == "tts" and isinstance(frame, TTSStoppedFrame):
            logger.info(
                "voice_timing last_tts_audio_delivered frames={} interrupted={}",
                self._audio_frames,
                self._interrupted,
            )
            self._audio_frames = 0
        if self._stage == "tts" and isinstance(frame, InterruptionFrame):
            self._interrupted = True
            logger.info("voice_timing assistant_output_interrupted")
        await self.push_frame(frame, direction)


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
    llm = GroqLLMService(
        api_key=groq_key,
        base_url="https://api.groq.com/openai/v1",
        settings=GroqLLMService.Settings(
            model=settings.groq_model,
            system_instruction=build_interviewer_instruction(context),
        ),
    )
    llm_context = LLMContext()
    vad_analyzer = await asyncio.to_thread(
        SileroVADAnalyzer,
        params=VADParams(stop_secs=settings.voice_endpointing_ms / 1000),
    )
    voice_timing: dict[str, float] = {}
    user_aggregator, assistant_aggregator = LLMContextAggregatorPair(
        llm_context,
        user_params=LLMUserAggregatorParams(vad_analyzer=vad_analyzer),
    )
    turn_processor = LiveInterviewTurnProcessor(
        interview_id=context.interview_id, settings=settings
    )
    pipeline = Pipeline(
        [
            transport.input(),
            stt,
            user_aggregator,
            turn_processor,
            VoiceTimingProcessor(voice_timing, "request"),
            llm,
            VoiceTimingProcessor(voice_timing, "llm"),
            tts,
            transport.output(),
            VoiceTimingProcessor(voice_timing, "tts"),
            assistant_aggregator,
        ]
    )
    worker = PipelineWorker(
        pipeline,
        params=PipelineParams(enable_metrics=True, enable_usage_metrics=True),
        observers=[],
    )
    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)

    @user_aggregator.event_handler("on_user_turn_stopped")
    async def on_user_turn_stopped(_aggregator, _message) -> None:
        voice_timing["candidate_speech_end"] = time.perf_counter()
        logger.info("voice_timing candidate_speech_end")

    @user_aggregator.event_handler("on_user_turn_message_added")
    async def on_user_turn_message_added(_aggregator, _message) -> None:
        stopped = voice_timing.get("candidate_speech_end")
        logger.info(
            "voice_timing final_stt_transcript_received latency_ms={}",
            round((time.perf_counter() - stopped) * 1000) if stopped else None,
        )

    @worker.rtvi.event_handler("on_client_ready")
    async def on_client_ready(rtvi) -> None:
        opening = await asyncio.to_thread(initial_voice_instruction, context.interview_id)
        llm_context.add_message(
            {
                "role": "developer",
                "content": opening
                or "Begin the prepared mock interview now and ask one saved question at a time.",
            }
        )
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
