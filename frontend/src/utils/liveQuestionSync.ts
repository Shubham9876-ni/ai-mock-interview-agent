import type { LiveInterviewState } from "../types/api";
import type { VoiceUiStatus } from "./voiceStatus";

/** Sent by the voice server when the bot starts speaking a new question. */
export const QUESTION_CHANGED_MESSAGE = "interview_question_changed";

export interface QuestionChangedMessage {
  type: typeof QUESTION_CHANGED_MESSAGE;
  turn_id: string;
}

export function isQuestionChangedMessage(data: unknown): data is QuestionChangedMessage {
  return (
    typeof data === "object"
    && data !== null
    && (data as { type?: unknown }).type === QUESTION_CHANGED_MESSAGE
    && typeof (data as { turn_id?: unknown }).turn_id === "string"
  );
}

/**
 * How often to re-read the live state. While the voice connection is up, the
 * server announces each new question, so polling is only a fallback.
 */
export function livePollIntervalMs(status: VoiceUiStatus): number {
  return status === "connected" ? 5000 : 2500;
}

/** Whether two live states show the same thing, so a re-render can be skipped. */
export function sameLiveState(a: LiveInterviewState | null, b: LiveInterviewState | null): boolean {
  if (a === b) return true;
  if (!a || !b) return false;
  return (
    a.status === b.status
    && a.stage === b.stage
    && a.followup_count === b.followup_count
    && a.questions_asked === b.questions_asked
    && a.total_questions === b.total_questions
    && a.started_at === b.started_at
    && a.completed_at === b.completed_at
    && (a.current_question?.id ?? null) === (b.current_question?.id ?? null)
    && (a.current_question?.question_text ?? null) === (b.current_question?.question_text ?? null)
  );
}

/**
 * Hands out request numbers so only the newest live-state response is used.
 * A slow older request (for example a poll) must not overwrite newer state.
 */
export function createLatestRequestGate() {
  let latest = 0;
  return {
    begin(): number {
      latest += 1;
      return latest;
    },
    isLatest(request: number): boolean {
      return request === latest;
    },
  };
}
