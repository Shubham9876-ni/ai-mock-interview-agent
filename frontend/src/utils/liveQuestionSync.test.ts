import { describe, expect, it } from "vitest";
import type { LiveInterviewState } from "../types/api";
import {
  createLatestRequestGate,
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
});
