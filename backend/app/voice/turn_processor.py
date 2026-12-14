"""Persist finalized Pipecat user turns before the existing Groq response runs."""

from __future__ import annotations

import asyncio
import time

from backend.app.core.config import Settings
from backend.app.interview.engine import process_voice_turn
from loguru import logger
from pipecat.frames.frames import Frame, LLMContextFrame
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor


class LiveInterviewTurnProcessor(FrameProcessor):
    """Route each finalized user aggregation through the persistent A8 engine."""

    def __init__(self, *, interview_id, settings: Settings) -> None:
        super().__init__()
        self.interview_id = interview_id
        self.settings = settings
        self._last_user_message_count = 0

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMContextFrame) and direction == FrameDirection.DOWNSTREAM:
            messages = frame.context.get_messages()
            user_text = next(
                (
                    message.get("content")
                    for message in reversed(messages)
                    if isinstance(message, dict)
                    and message.get("role") == "user"
                    and isinstance(message.get("content"), str)
                ),
                None,
            )
            user_message_count = sum(
                isinstance(message, dict) and message.get("role") == "user"
                for message in messages
            )
            if user_text and user_text.strip() and user_message_count > self._last_user_message_count:
                self._last_user_message_count = user_message_count
                started_at = time.perf_counter()
                logger.info("voice_timing turn_processor_started")
                instruction = await asyncio.to_thread(
                    process_voice_turn,
                    self.interview_id,
                    user_text,
                    self.settings,
                )
                logger.info(
                    "voice_timing answer_persistence_completed latency_ms={}",
                    round((time.perf_counter() - started_at) * 1000),
                )
                if instruction:
                    current_messages = [
                        message
                        for message in messages
                        if not (
                            isinstance(message, dict)
                            and message.get("role") == "system"
                            and isinstance(message.get("content"), str)
                            and message["content"].startswith("A8_LIVE_INSTRUCTION:")
                        )
                    ]
                    current_messages.append(
                        {
                            "role": "system",
                            "content": f"A8_LIVE_INSTRUCTION: {instruction}",
                        }
                    )
                    frame.context.set_messages(current_messages)
        await self.push_frame(frame, direction)
