"""Persist finalized Pipecat user turns before the existing Groq response runs.

Two rules keep the saved interview in step with what the candidate heard:

1. Saving a turn cannot be cancelled. When the candidate starts speaking again,
   Pipecat cancels this processor's in-flight frame. The database work runs in
   its own task, so it still finishes, and its instruction is kept and applied
   to the next context frame instead of being lost.
2. A saved answer's reply (a follow-up or the next question) must be heard
   before a new answer is accepted. Until an assistant turn delivers it, more
   speech from the candidate is added to that same answer, so nothing is saved
   against a question the candidate never heard.
"""

from __future__ import annotations

import asyncio
import re
import time
from uuid import UUID, uuid4

from loguru import logger
from pipecat.frames.frames import Frame, LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from backend.app.core.config import Settings
from backend.app.interview.engine import append_voice_continuation, process_voice_turn

INSTRUCTION_PREFIX = "A8_LIVE_INSTRUCTION:"
# Share of the prompt's words that must appear in an interrupted reply for the
# candidate to count as having heard the prompt.
_PROMPT_HEARD_RATIO = 0.8


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text.casefold())


def prompt_was_spoken(prompt: str | None, spoken_text: str) -> bool:
    """Return whether the bot's spoken text contains (nearly all of) the prompt."""
    prompt_words = _words(prompt or "")
    if not prompt_words:
        return False
    spoken = set(_words(spoken_text))
    heard = sum(word in spoken for word in prompt_words)
    return heard / len(prompt_words) >= _PROMPT_HEARD_RATIO


def _apply_instruction(context: LLMContext, instruction: str) -> None:
    """Replace the previous live instruction with the current one."""
    messages = [
        message
        for message in context.get_messages()
        if not (
            isinstance(message, dict)
            and message.get("role") == "system"
            and isinstance(message.get("content"), str)
            and message["content"].startswith(INSTRUCTION_PREFIX)
        )
    ]
    messages.append({"role": "system", "content": f"{INSTRUCTION_PREFIX} {instruction}"})
    context.set_messages(messages)


class LiveInterviewTurnProcessor(FrameProcessor):
    """Route each finalized user aggregation through the persistent A8 engine."""

    def __init__(self, *, interview_id: UUID, settings: Settings) -> None:
        super().__init__()
        self.interview_id = interview_id
        self.settings = settings
        # Identifies this voice session's turns, so a replayed turn event is
        # stored once while the same words on a later turn are kept.
        self._session_key = uuid4().hex
        self._processed_user_messages = 0
        self._work: asyncio.Task | None = None
        self._instruction: str | None = None
        self._unheard_answer_id: UUID | None = None
        self._unheard_prompt: str | None = None

    def assistant_turn_finished(self, spoken_text: str, interrupted: bool) -> None:
        """Record whether the bot delivered the reply to the last saved answer.

        Called from the assistant aggregator's ``on_assistant_turn_stopped``.
        """
        if self._unheard_answer_id is None:
            return
        if not interrupted or prompt_was_spoken(self._unheard_prompt, spoken_text):
            self._unheard_answer_id = None
            self._unheard_prompt = None

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMContextFrame) and direction == FrameDirection.DOWNSTREAM:
            await self._handle_context(frame.context)
        await self.push_frame(frame, direction)

    async def _handle_context(self, context: LLMContext) -> None:
        # Turns are saved one at a time. Waiting is shielded: if this frame is
        # interrupted, the earlier turn's saving still completes.
        if self._work is not None and not self._work.done():
            await asyncio.shield(self._work)

        user_texts = [
            message["content"]
            for message in context.get_messages()
            if isinstance(message, dict)
            and message.get("role") == "user"
            and isinstance(message.get("content"), str)
        ]
        # Every user message not yet saved, including one whose frame was
        # cancelled by an interruption before its saving started.
        new_texts = [
            text.strip() for text in user_texts[self._processed_user_messages :] if text.strip()
        ]
        if new_texts:
            self._processed_user_messages = len(user_texts)
            turn_id = f"{self._session_key}:{len(user_texts)}"
            self._work = self.create_task(
                self._save_turn(" ".join(new_texts), turn_id), "save_interview_turn"
            )
            await asyncio.shield(self._work)

        if self._instruction:
            _apply_instruction(context, self._instruction)

    async def _save_turn(self, text: str, turn_id: str) -> None:
        """Save one candidate turn. Runs as its own task so interruptions cannot cancel it."""
        started_at = time.perf_counter()
        logger.info("voice_timing turn_processor_started")
        try:
            if self._unheard_answer_id is not None:
                # The reply to the previous answer was not heard: the candidate
                # is still answering. Keep the same instruction.
                await asyncio.to_thread(
                    append_voice_continuation, self.interview_id, self._unheard_answer_id, text
                )
                return
            outcome = await asyncio.to_thread(
                process_voice_turn, self.interview_id, text, self.settings, turn_id
            )
        except Exception as exc:  # noqa: BLE001 - a failed save must not stop the call
            # Never log transcript text. The bot keeps its last instruction.
            logger.error("Live interview turn could not be saved: {}", type(exc).__name__)
            return
        finally:
            logger.info(
                "voice_timing answer_persistence_completed latency_ms={}",
                round((time.perf_counter() - started_at) * 1000),
            )
        if outcome is None or outcome.duplicate:
            return
        if outcome.instruction:
            self._instruction = outcome.instruction
        self._unheard_answer_id = outcome.answer_id
        self._unheard_prompt = outcome.prompt
