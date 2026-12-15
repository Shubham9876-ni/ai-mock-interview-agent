import type { InterviewStatus } from "../types/api";
import type { VoiceUiStatus } from "./voiceStatus";

/** Whether the backend has closed the interview (by the interviewer or the user). */
export function isInterviewClosed(status: InterviewStatus | null | undefined): boolean {
  return status === "completed" || status === "cancelled";
}

/**
 * Whether the live page must shut down its microphone, webcam and voice
 * connection because the backend completed the interview on its own (for
 * example after the interviewer's closing remarks). Runs once: an interview
 * the page has already ended needs nothing more.
 */
export function shouldFinishLiveSession(
  serverStatus: InterviewStatus | null | undefined,
  uiStatus: VoiceUiStatus,
): boolean {
  return isInterviewClosed(serverStatus) && uiStatus !== "ended";
}
