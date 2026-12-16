import type { LiveInterviewState } from "../types/api";
import type { VoiceUiStatus } from "./voiceStatus";

/** Sent by the voice server when the bot starts speaking a new question. */
export const QUESTION_CHANGED_MESSAGE = "interview_question_changed";

export interface QuestionChangedMessage {
  type: typeof QUESTION_CHANGED_MESSAGE;
  turn_id: string;
  /** Follow-up number now being asked (0 for a saved question). */
  followup_count?: number;
  /** Text of the follow-up being asked; follow-ups are not saved questions. */
  followup_prompt?: string | null;
}

/** A follow-up the interviewer started asking, shown under the saved question. */
export interface SpokenFollowup {
  followupCount: number;
  text: string;
}

/** The follow-up carried by a server message, or null for a saved question. */
export function followupFromMessage(message: QuestionChangedMessage): SpokenFollowup | null {
  const text = typeof message.followup_prompt === "string" ? message.followup_prompt.trim() : "";
  const count = typeof message.followup_count === "number" ? message.followup_count : 0;
  return text && count > 0 ? { followupCount: count, text } : null;
}

/**
 * The follow-up to display: only while the backend reports the same follow-up
 * number, so a stale follow-up never stays on screen after the interview moves on.
 */
export function followupToShow(state: LiveInterviewState | null, spoken: SpokenFollowup | null): string | null {
  if (!state || !spoken || state.followup_count === 0) return null;
  return state.followup_count === spoken.followupCount ? spoken.text : null;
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
