"""Persist finalized Pipecat user turns before the existing Groq response runs.

Two rules keep the saved interview in step with what the candidate heard:

1. Saving a turn cannot be cancelled. When the candidate starts speaking again,
   Pipecat cancels this processor's in-flight frame. The database work runs in
   its own task, so it still finishes, and its instruction is kept and applied
   to the next context frame instead of being lost.
2. A saved answer's reply (a follow-up or the next question) must be heard
   before a new answer is accepted. Until an assistant turn delivers it, more
   speech from the candidate is added to that same answer, so nothing is saved
   against a question the candidate never heard. The one exception: asking to
   move on ("Next question, please") over a follow-up the candidate never heard
   moves the interview on instead of repeating that follow-up.

The interview engine alone decides which question comes next. Its instruction
is kept as one ``developer`` message at the end of the context (replacing the
previous one), and only the most recent conversation messages are kept, so
each Groq request stays small and never carries stale instructions.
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
from backend.app.interview.engine import (
    append_voice_continuation,
    is_skip_request,
    process_voice_turn,
    skip_unheard_followup,
)
from backend.app.voice.timing import VoiceTurnTimeline

INSTRUCTION_PREFIX = "A8_LIVE_INSTRUCTION:"
INSTRUCTION_ROLE = "developer"
# User and assistant messages kept in the LLM context. The current question
# comes from the engine's instruction, so the bot needs only the last few
# exchanges to acknowledge an answer naturally.
MAX_HISTORY_MESSAGES = 6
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


def _is_instruction(message: object) -> bool:
    return (
        isinstance(message, dict)
        and isinstance(message.get("content"), str)
        and message["content"].startswith(INSTRUCTION_PREFIX)
    )


def _is_user_text(message: object) -> bool:
    return (
        isinstance(message, dict)
        and message.get("role") == "user"
        and isinstance(message.get("content"), str)
    )


def apply_instruction(context: LLMContext, instruction: str) -> None:
    """Replace the previous live instruction with the current one, at the end."""
    messages = [message for message in context.get_messages() if not _is_instruction(message)]
    messages.append({"role": INSTRUCTION_ROLE, "content": f"{INSTRUCTION_PREFIX} {instruction}"})
    context.set_messages(messages)


def trim_history(context: LLMContext, max_messages: int = MAX_HISTORY_MESSAGES) -> int:
    """Drop the oldest user/assistant messages beyond ``max_messages``.

    Returns how many user text messages were removed.
    """
    messages = context.get_messages()
    conversation = [
        index
        for index, message in enumerate(messages)
        if isinstance(message, dict) and message.get("role") in {"user", "assistant"}
    ]
    excess = len(conversation) - max_messages
    if excess <= 0:
        return 0
    dropped = set(conversation[:excess])
    removed_user_texts = sum(_is_user_text(messages[index]) for index in dropped)
    context.set_messages([m for index, m in enumerate(messages) if index not in dropped])
    return removed_user_texts


class LiveInterviewTurnProcessor(FrameProcessor):
    """Route each finalized user aggregation through the persistent A8 engine."""

    def __init__(
        self,
        *,
        interview_id: UUID,
        settings: Settings,
        timeline: VoiceTurnTimeline | None = None,
        max_history_messages: int = MAX_HISTORY_MESSAGES,
    ) -> None:
        super().__init__()
        self.interview_id = interview_id
        self.settings = settings
        self.timeline = timeline or VoiceTurnTimeline()
        self._max_history_messages = max_history_messages
        # Identifies this voice session's turns, so a replayed turn event is
        # stored once while the same words on a later turn are kept.
        self._session_key = uuid4().hex
        # User text messages in the current context that were already saved.
        # Trimming old history lowers it; ``_turn_number`` never goes back.
        self._processed_user_messages = 0
        self._turn_number = 0
        self._work: asyncio.Task | None = None
        self._instruction: str | None = None
        self._unheard_answer_id: UUID | None = None
        self._unheard_prompt: str | None = None
        # Whether ``_unheard_prompt`` is read out word for word (not by the LLM).
        self._unheard_prompt_read_out = False
        # The question to read out after the LLM's next reply, if any.
        self._prompt_to_read: str | None = None
        # What the browser must show next, sent when the bot starts saying it.
        self._question_update: dict[str, object] | None = None

    def mark_question_changed(self) -> None:
        """Record that the browser should refresh the question (e.g. the opening)."""
        self._question_update = {"followup_count": 0, "followup_prompt": None}

    def read_after_reply(self, prompt: str | None) -> None:
        """Read ``prompt`` out after the LLM's next reply (used for the opening)."""
        self._prompt_to_read = prompt.strip() if prompt and prompt.strip() else None

    def take_prompt_to_read(self) -> str | None:
        """The question to read out now that the LLM's reply ended (then reset)."""
        prompt, self._prompt_to_read = self._prompt_to_read, None
        return prompt

    def discard_prompt_to_read(self) -> None:
        """Drop a pending read-out (the candidate interrupted, or the LLM failed).

        The question stays unheard, so it is read out after the next reply.
        """
        self._prompt_to_read = None

    def take_question_changed(self) -> dict[str, object] | None:
        """The question update since the last call, if any (then reset).

        Follow-up questions are not saved as interview questions, so their
        text is included here; the browser shows it under the saved question.
        """
        update, self._question_update = self._question_update, None
        return update

    def assistant_turn_finished(self, spoken_text: str, interrupted: bool) -> None:
        """Record whether the bot delivered the reply to the last saved answer.

        Called from the assistant aggregator's ``on_assistant_turn_stopped``.
        """
        if self._unheard_answer_id is None:
            return
        if self._unheard_prompt_read_out:
            # The acknowledgement and the question are separate assistant
            # turns; only the turn that actually spoke the question counts.
            heard = prompt_was_spoken(self._unheard_prompt, spoken_text)
        else:
            heard = not interrupted or prompt_was_spoken(self._unheard_prompt, spoken_text)
        if heard:
            self._unheard_answer_id = None
            self._unheard_prompt = None
            self._unheard_prompt_read_out = False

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
            message["content"] for message in context.get_messages() if _is_user_text(message)
        ]
        # Every user message not yet saved, including one whose frame was
        # cancelled by an interruption before its saving started.
        new_texts = [
            text.strip() for text in user_texts[self._processed_user_messages :] if text.strip()
        ]
        self._processed_user_messages = len(user_texts)
        if new_texts:
            self._turn_number += 1
            turn_id = f"{self._session_key}:{self._turn_number}"
            self.timeline.turn_received()
            self.timeline.mark("turn_handler_started", messages=len(new_texts))
            self._work = self.create_task(
                self._save_turn(" ".join(new_texts), turn_id), "save_interview_turn"
            )
            await asyncio.shield(self._work)
            # Read the question out after the reply, also when the candidate
            # spoke over it last time (it is then still unheard).
            self._prompt_to_read = self._unheard_prompt if self._unheard_prompt_read_out else None

        self._processed_user_messages -= trim_history(context, self._max_history_messages)
        if self._instruction:
            apply_instruction(context, self._instruction)

    async def _save_turn(self, text: str, turn_id: str) -> None:
        """Save one candidate turn. Runs as its own task so interruptions cannot cancel it."""
        started_at = time.perf_counter()
        decision = "failed"
        outcome = None
        try:
            if self._unheard_answer_id is not None:
                if is_skip_request(text):
                    outcome = await asyncio.to_thread(
                        skip_unheard_followup, self.interview_id, self._unheard_answer_id, text
                    )
                if outcome is None:
                    # The reply to the previous answer was not heard: the
                    # candidate is still answering. Keep the same instruction.
                    await asyncio.to_thread(
                        append_voice_continuation, self.interview_id, self._unheard_answer_id, text
                    )
                    decision = "continuation"
                    return
            else:
                outcome = await asyncio.to_thread(
                    process_voice_turn, self.interview_id, text, self.settings, turn_id
                )
        except asyncio.CancelledError:
            # Only at shutdown; the database call itself still completes.
            decision = "cancelled"
            raise
        except Exception as exc:  # noqa: BLE001 - a failed save must not stop the call
            # Never log transcript text. The bot keeps its last instruction.
            logger.error("Live interview turn could not be saved: {}", type(exc).__name__)
            return
        finally:
            if outcome is not None:
                decision = _decision_name(outcome)
            self.timeline.mark(
                "answer_saved_and_engine_decided",
                decision=decision,
                duration_ms=round((time.perf_counter() - started_at) * 1000),
            )
        if outcome is None or outcome.duplicate:
            return
        if outcome.instruction:
            self._instruction = outcome.instruction
        self._unheard_answer_id = outcome.answer_id
        self._unheard_prompt = outcome.prompt
        self._unheard_prompt_read_out = bool(outcome.prompt and outcome.speak_prompt)
        if outcome.prompt:
            followup_count = outcome.state.followup_count
            self._question_update = {
                "followup_count": followup_count,
                "followup_prompt": outcome.prompt if followup_count > 0 else None,
            }
            current = outcome.state.current_question
            self.timeline.mark(
                "question_state_updated",
                question_order=current.question_order if current else None,
            )


def _decision_name(outcome) -> str:
    if outcome.duplicate:
        return "duplicate"
    if outcome.answer_id is None:
        return "closing_reply"
    if outcome.state.followup_count:
        return "follow_up"
    if outcome.state.current_question is None:
        return "no_question"
    return f"next_{outcome.state.stage}"
