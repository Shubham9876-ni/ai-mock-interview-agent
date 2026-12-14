import { apiClient } from "./client";

export type VoiceSessionState = "starting" | "connecting" | "connected" | "disconnected" | "failed" | "ended";

export interface VoiceSessionResponse {
  session_id: string;
  interview_id: string;
  status: VoiceSessionState;
  offer_url: string;
  ice_servers: RTCIceServer[];
}

export interface VoiceSessionStatus {
  session_id: string;
  interview_id: string;
  status: VoiceSessionState;
  created_at: string | null;
  connected: boolean;
}

export async function startVoiceSession(interviewId: string): Promise<VoiceSessionResponse> {
  const { data } = await apiClient.post<VoiceSessionResponse>("/voice/sessions", null, {
    params: { interview_id: interviewId },
  });
  return data;
}

export async function getVoiceSession(sessionId: string): Promise<VoiceSessionStatus> {
  const { data } = await apiClient.get<VoiceSessionStatus>(`/voice/sessions/${sessionId}`);
  return data;
}

export async function endVoiceSession(
  sessionId: string,
  status: "completed" | "cancelled" = "completed",
): Promise<VoiceSessionStatus> {
  const { data } = await apiClient.post<VoiceSessionStatus>(`/voice/sessions/${sessionId}/end`, { status });
  return data;
}

export async function endInterview(
  interviewId: string,
  status: "completed" | "cancelled" = "completed",
): Promise<void> {
  await apiClient.post(`/interviews/${interviewId}/end`, null, { params: { status } });
}

export async function discardVoiceSession(sessionId: string): Promise<void> {
  await apiClient.delete(`/voice/sessions/${sessionId}`);
}
