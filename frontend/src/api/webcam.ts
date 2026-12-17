import axios from "axios";
import { apiClient } from "./client";

export interface LookingAwayInterval {
  started_at: string;
  ended_at: string;
  duration_seconds: number;
}

export interface WebcamStats {
  session_id: string;
  interview_id: string;
  status: "active" | "stopped";
  started_at: string | null;
  stopped_at: string | null;
  monitoring_duration_seconds: number;
  face_detected_seconds: number;
  no_face_seconds: number;
  multiple_face_event_count: number;
  multiple_face_event_timestamps: string[];
  looking_away_duration_seconds: number;
  looking_away_intervals: LookingAwayInterval[];
  head_direction_counts: Record<string, number>;
  face_count: number | null;
  head_direction: string | null;
  looking_away: boolean;
  last_sample_at: string | null;
}

function clientStorageKey(interviewId: string): string {
  return `mockcoach.webcam.client.${interviewId}`;
}

function createUuid(): string {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
  const bytes = globalThis.crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = [...bytes].map((byte) => byte.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

export function getWebcamClientSessionId(interviewId: string): string {
  const key = clientStorageKey(interviewId);
  try {
    const previous = sessionStorage.getItem(key);
    if (previous) return previous;
    const next = createUuid();
    sessionStorage.setItem(key, next);
    return next;
  } catch {
    return createUuid();
  }
}

export async function startWebcamMonitoring(
  interviewId: string,
  clientSessionId: string,
): Promise<WebcamStats> {
  const response = await apiClient.post<WebcamStats>(`/interviews/${interviewId}/webcam`, {
    client_session_id: clientSessionId,
  });
  return response.data;
}

export async function submitWebcamFrame(sessionId: string, frame: Blob): Promise<WebcamStats> {
  const response = await apiClient.post<WebcamStats>(
    `/interviews/webcam/sessions/${sessionId}/frames`,
    frame,
    { headers: { "Content-Type": "image/jpeg" } },
  );
  return response.data;
}

export async function stopWebcamMonitoring(sessionId: string): Promise<WebcamStats> {
  const response = await apiClient.post<WebcamStats>(
    `/interviews/webcam/sessions/${sessionId}/stop`,
  );
  return response.data;
}

/** Final webcam totals for an interview, or null when monitoring was never used. */
export async function getWebcamStats(interviewId: string): Promise<WebcamStats | null> {
  try {
    const response = await apiClient.get<WebcamStats>(`/interviews/${interviewId}/webcam`);
    return response.data;
  } catch (reason) {
    if (axios.isAxiosError(reason) && reason.response?.status === 404) return null;
    throw reason;
  }
}
