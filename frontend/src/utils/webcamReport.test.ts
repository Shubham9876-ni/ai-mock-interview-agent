import { describe, expect, it } from "vitest";
import type { WebcamStats } from "../api/webcam";
import { formatDuration, summarizeWebcam } from "./webcamReport";

function stats(overrides: Partial<WebcamStats> = {}): WebcamStats {
  return {
    session_id: "s",
    interview_id: "i",
    status: "stopped",
    started_at: "2026-12-17T10:00:00+00:00",
    stopped_at: "2026-12-17T10:05:00+00:00",
    monitoring_duration_seconds: 300,
    face_detected_seconds: 270,
    no_face_seconds: 30,
    multiple_face_event_count: 2,
    multiple_face_event_timestamps: ["2026-12-17T10:00:31+00:00", "2026-12-17T10:02:05+00:00"],
    looking_away_duration_seconds: 12,
    looking_away_intervals: [],
    head_direction_counts: { center: 240, right: 40, down: 20, unknown: 10 },
    face_count: null,
    head_direction: null,
    looking_away: false,
    last_sample_at: null,
    ...overrides,
  };
}

describe("webcam report summary", () => {
  it("reports face visibility, multiple-face times and head direction shares", () => {
    const summary = summarizeWebcam(stats());
    expect(summary.faceVisiblePercent).toBe(90);
    expect(summary.multipleFaceEvents).toBe(2);
    expect(summary.multipleFaceOffsets.map(formatDuration)).toEqual(["0:31", "2:05"]);
    // "unknown" samples are left out of the direction shares.
    expect(summary.directions).toEqual([
      { direction: "center", percent: 80 },
      { direction: "right", percent: 13 },
      { direction: "down", percent: 7 },
    ]);
  });

  it("handles a session with no observations", () => {
    const summary = summarizeWebcam(stats({
      monitoring_duration_seconds: 0,
      face_detected_seconds: 0,
      no_face_seconds: 0,
      multiple_face_event_count: 0,
      multiple_face_event_timestamps: [],
      head_direction_counts: {},
    }));
    expect(summary.faceVisiblePercent).toBeNull();
    expect(summary.multipleFaceOffsets).toEqual([]);
    expect(summary.directions).toEqual([]);
  });

  it("formats durations as minutes and seconds", () => {
    expect(formatDuration(0)).toBe("0:00");
    expect(formatDuration(65.9)).toBe("1:05");
    expect(formatDuration(-3)).toBe("0:00");
  });
});
