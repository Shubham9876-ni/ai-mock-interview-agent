"""Per-turn voice timing logs, correlated by a turn id.

Every candidate turn gets a short id (``t1``, ``t2``, ...) when it ends.
Pipecat reports the end twice, in no fixed order: its
``on_user_turn_message_added`` event (run as its own task) and the transcript
reaching the turn processor.
Whichever comes first starts the turn and the other joins it, so both always
log the same id. Each later stage of that turn (transcript, saving, the engine
decision, the Groq request, the first audio, the question shown in the browser)
logs the same id and the time since the candidate stopped speaking, so one
answer can be followed through the whole pipeline with ``grep turn=t3``.

Only stage names, ids, durations and counts are logged: never transcript text,
resume content, or credentials.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from loguru import logger

OPENING_TURN_ID = "t0"


class VoiceTurnTimeline:
    """Track the current turn id and log its stages."""

    def __init__(self, clock: Callable[[], float] = time.perf_counter) -> None:
        self._clock = clock
        self._turn_number = 0
        self._speech_end: float | None = None
        self._marked: set[str] = set()
        self._awaiting: str | None = None
        self.turn_id = OPENING_TURN_ID

    def begin_turn(self) -> str:
        """Start a new turn now; return its id."""
        self._turn_number += 1
        self.turn_id = f"t{self._turn_number}"
        self._speech_end = self._clock()
        self._marked = set()
        self._awaiting = None
        self.mark("candidate_speech_end")
        return self.turn_id

    def _join_or_begin(self, source: str, other: str) -> str:
        if self._awaiting == source:
            self._awaiting = None
            return self.turn_id
        turn_id = self.begin_turn()
        self._awaiting = other
        return turn_id

    def transcript_added(self) -> str:
        """Called from Pipecat's ``on_user_turn_message_added`` event."""
        return self._join_or_begin("event", "processor")

    def turn_received(self) -> str:
        """Called when the turn processor receives the turn's new transcript."""
        return self._join_or_begin("processor", "event")

    def elapsed_ms(self) -> int | None:
        """Milliseconds since the current turn's speech end, if known."""
        if self._speech_end is None:
            return None
        return round((self._clock() - self._speech_end) * 1000)

    def mark(self, stage: str, *, once: bool = False, **fields: object) -> None:
        """Log one stage of the current turn. ``once`` skips repeats of the stage."""
        if once and stage in self._marked:
            return
        self._marked.add(stage)
        extra = "".join(f" {name}={value}" for name, value in fields.items())
        logger.info(
            "voice_timing turn={} stage={} since_speech_end_ms={}{}",
            self.turn_id,
            stage,
            self.elapsed_ms(),
            extra,
        )
