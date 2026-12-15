import { describe, expect, it } from "vitest";
import { isInterviewClosed, shouldFinishLiveSession } from "./liveCompletion";

describe("isInterviewClosed", () => {
  it("treats completed and cancelled interviews as closed", () => {
    expect(isInterviewClosed("completed")).toBe(true);
    expect(isInterviewClosed("cancelled")).toBe(true);
  });

  it("keeps created and in-progress interviews open", () => {
    expect(isInterviewClosed("created")).toBe(false);
    expect(isInterviewClosed("in_progress")).toBe(false);
    expect(isInterviewClosed(undefined)).toBe(false);
  });
});

describe("shouldFinishLiveSession", () => {
  it("shuts down a connected or reconnecting page when the server completes the interview", () => {
    expect(shouldFinishLiveSession("completed", "connected")).toBe(true);
    expect(shouldFinishLiveSession("completed", "disconnected")).toBe(true);
    expect(shouldFinishLiveSession("completed", "idle")).toBe(true);
  });

  it("does nothing while the interview is still open or already ended on the page", () => {
    expect(shouldFinishLiveSession("in_progress", "connected")).toBe(false);
    expect(shouldFinishLiveSession("completed", "ended")).toBe(false);
  });
});
