import type { WebcamStats } from "../api/webcam";

export interface DirectionShare {
  direction: string;
  percent: number;
}

export interface WebcamReportSummary {
  monitoringSeconds: number;
  faceVisiblePercent: number | null;
  faceSeconds: number;
  noFaceSeconds: number;
  multipleFaceEvents: number;
  /** Seconds after monitoring started at which each multiple-face event began. */
  multipleFaceOffsets: number[];
  /** Share of analysed samples per head direction, largest first; "unknown" excluded. */
  directions: DirectionShare[];
}

const DIRECTION_ORDER = ["center", "left", "right", "up", "down"];

/** Turn the stored webcam totals into the figures shown in the final report. */
export function summarizeWebcam(stats: WebcamStats): WebcamReportSummary {
  const monitoring = Math.max(0, stats.monitoring_duration_seconds);
  const observed = Math.max(0, stats.face_detected_seconds) + Math.max(0, stats.no_face_seconds);
  const started = stats.started_at ? Date.parse(stats.started_at) : Number.NaN;
  const offsets = stats.multiple_face_event_timestamps
    .map((timestamp) => (Date.parse(timestamp) - started) / 1000)
    .filter((seconds) => Number.isFinite(seconds) && seconds >= 0);

  const counts = Object.entries(stats.head_direction_counts ?? {})
    .filter(([direction, count]) => DIRECTION_ORDER.includes(direction) && count > 0);
  const total = counts.reduce((sum, [, count]) => sum + count, 0);
  const directions = counts
    .map(([direction, count]) => ({ direction, percent: Math.round((count / total) * 100) }))
    .sort((a, b) => b.percent - a.percent || DIRECTION_ORDER.indexOf(a.direction) - DIRECTION_ORDER.indexOf(b.direction));

  return {
    monitoringSeconds: monitoring,
    faceVisiblePercent: observed > 0 ? Math.round((stats.face_detected_seconds / observed) * 100) : null,
    faceSeconds: Math.max(0, stats.face_detected_seconds),
    noFaceSeconds: Math.max(0, stats.no_face_seconds),
    multipleFaceEvents: stats.multiple_face_event_count,
    multipleFaceOffsets: offsets,
    directions,
  };
}

export function formatDuration(seconds: number): string {
  const whole = Math.floor(Math.max(0, seconds));
  return `${Math.floor(whole / 60)}:${(whole % 60).toString().padStart(2, "0")}`;
}
