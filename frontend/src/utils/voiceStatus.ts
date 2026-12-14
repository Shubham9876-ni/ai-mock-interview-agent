import type { TransportState } from "@pipecat-ai/client-js";

export type VoiceUiStatus = "idle" | "starting" | "connecting" | "connected" | "disconnected" | "failed" | "ended";

export function mapTransportState(state: TransportState, current: VoiceUiStatus): VoiceUiStatus {
  if (state === "connected" || state === "ready") return "connected";
  if (state === "connecting" || state === "initializing") return "connecting";
  if (state === "error") return "failed";
  if (state === "disconnected" || state === "disconnecting") {
    return current === "ended" ? "ended" : "disconnected";
  }
  return current;
}
