import { describe, expect, it } from "vitest";
import { mapTransportState } from "./voiceStatus";

describe("mapTransportState", () => {
  it("maps connecting and ready transport states to the interview UI", () => {
    expect(mapTransportState("connecting", "starting")).toBe("connecting");
    expect(mapTransportState("ready", "connecting")).toBe("connected");
  });

  it("shows failed and unexpected disconnect states", () => {
    expect(mapTransportState("error", "connecting")).toBe("failed");
    expect(mapTransportState("disconnected", "connected")).toBe("disconnected");
  });

  it("preserves an explicitly ended interview after transport teardown", () => {
    expect(mapTransportState("disconnected", "ended")).toBe("ended");
  });
});
