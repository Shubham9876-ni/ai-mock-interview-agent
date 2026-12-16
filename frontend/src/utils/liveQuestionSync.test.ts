import { describe, expect, it } from "vitest";
import type { LiveInterviewState } from "../types/api";
import {
  createLatestRequestGate,
  followupFromMessage,
  followupToShow,
  isQuestionChangedMessage,
  livePollIntervalMs,
  sameLiveState,
} from "./liveQuestionSync";

function state(overrides: Partial<LiveInterviewState> = {}): LiveInterviewState {
  return {
    interview_id: "interview-1",
    status: "in_progress",
    stage: "resume_based",
    current_question: { id: "q1", question_text: "Tell me about your project.", category: "resume_based", question_order: 1 },
    followup_count: 0,
    questions_asked: 1,
    total_questions: 5,
    started_at: "2026-12-16T10:00:00Z",
    completed_at: null,
    ...overrides,
  } as LiveInterviewState;
}

describe("live question sync", () => {
  it("recognises only the server's question-changed message", () => {
    expect(isQuestionChangedMessage({ type: "interview_question_changed", turn_id: "t3" })).toBe(true);
    expect(isQuestionChangedMessage({ type: "something_else", turn_id: "t3" })).toBe(false);
    expect(isQuestionChangedMessage({ type: "interview_question_changed" })).toBe(false);
    expect(isQuestionChangedMessage(null)).toBe(false);
  });

  it("polls less often while the server announces question changes", () => {
    expect(livePollIntervalMs("connected")).toBe(5000);
    expect(livePollIntervalMs("connecting")).toBe(2500);
  });

  it("treats unchanged state as the same, so the page does not re-render", () => {
    expect(sameLiveState(state(), state())).toBe(true);
    expect(sameLiveState(state(), state({ followup_count: 1 }))).toBe(false);
    expect(sameLiveState(state(), state({
      current_question: { id: "q2", question_text: "Next?", category: "technical", question_order: 2 },
    } as Partial<LiveInterviewState>))).toBe(false);
    expect(sameLiveState(null, state())).toBe(false);
  });

  it("uses only the newest response when requests finish out of order", () => {
    const gate = createLatestRequestGate();
    const olderPoll = gate.begin();
    const newerEventRefresh = gate.begin();
    expect(gate.isLatest(newerEventRefresh)).toBe(true);
    expect(gate.isLatest(olderPoll)).toBe(false);
  });

  it("shows the spoken follow-up only while the backend is on that follow-up", () => {
    const spoken = followupFromMessage({
      type: "interview_question_changed",
      turn_id: "t4",
      followup_count: 1,
      followup_prompt: "Which metric did you use?",
    });
    expect(spoken).toEqual({ followupCount: 1, text: "Which metric did you use?" });
    expect(followupToShow(state({ followup_count: 1 }), spoken)).toBe("Which metric did you use?");
    // The interview moved on to a saved question or a second follow-up.
    expect(followupToShow(state({ followup_count: 0 }), spoken)).toBeNull();
    expect(followupToShow(state({ followup_count: 2 }), spoken)).toBeNull();
  });

  it("treats a saved-question message as clearing the follow-up", () => {
    expect(followupFromMessage({ type: "interview_question_changed", turn_id: "t5", followup_count: 0, followup_prompt: null })).toBeNull();
    expect(followupFromMessage({ type: "interview_question_changed", turn_id: "t0" })).toBeNull();
  });
});
