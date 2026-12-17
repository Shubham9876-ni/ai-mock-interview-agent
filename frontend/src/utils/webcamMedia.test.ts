import { describe, expect, it, vi } from "vitest";
import {
  captureLowResolutionJpeg,
  faceStatusLabel,
  requestWebcamStream,
  stopWebcamStream,
  webcamPermissionError,
} from "./webcamMedia";

describe("webcam media helpers", () => {
  it("reports camera permission denial without requesting audio", async () => {
    const getUserMedia = vi.fn().mockRejectedValue(new DOMException("Denied", "NotAllowedError"));
    await expect(requestWebcamStream(getUserMedia)).rejects.toMatchObject({ name: "NotAllowedError" });
    expect(webcamPermissionError(new DOMException("Denied", "NotAllowedError"))).toMatch(/voice practice can continue/i);
    expect(getUserMedia).toHaveBeenCalledWith({
      audio: false,
      video: { width: { ideal: 640, max: 640 }, height: { ideal: 480, max: 480 }, facingMode: "user" },
    });
  });

  it("stops every webcam track when monitoring is stopped", () => {
    const tracks = [{ stop: vi.fn() }, { stop: vi.fn() }];
    stopWebcamStream({ getTracks: () => tracks } as unknown as MediaStream);
    tracks.forEach((track) => expect(track.stop).toHaveBeenCalledOnce());
  });

  it("creates a JPEG sample bounded to 640 px wide", async () => {
    const blob = new Blob(["jpeg"], { type: "image/jpeg" });
    const drawImage = vi.fn();
    let encodedWidth = 0;
    const canvas = {
      width: 0,
      height: 0,
      getContext: () => ({ drawImage }),
      toBlob: (callback: BlobCallback) => callback(blob),
    } as unknown as HTMLCanvasElement;
    Object.defineProperty(canvas, "width", { get: () => encodedWidth, set: (value: number) => { encodedWidth = value; } });
    const frame = await captureLowResolutionJpeg(
      { readyState: 2, videoWidth: 1280, videoHeight: 720 } as HTMLVideoElement,
      () => canvas,
    );
    expect(frame.type).toBe("image/jpeg");
    expect(encodedWidth).toBe(640);
    expect(drawImage).toHaveBeenCalledOnce();
  });

  it("labels the face status of a fresh sample, including several faces", () => {
    expect(faceStatusLabel(0, 1_000, 2_000, 4_000)).toBe("No face detected");
    expect(faceStatusLabel(1, 1_000, 2_000, 4_000)).toBe("Face detected");
    expect(faceStatusLabel(2, 1_000, 2_000, 4_000)).toBe("2 faces detected");
  });

  it("does not show an old or missing sample as the current face status", () => {
    expect(faceStatusLabel(1, 1_000, 6_000, 4_000)).toBe("Waiting for sample");
    expect(faceStatusLabel(null, 1_000, 2_000, 4_000)).toBe("Waiting for sample");
    expect(faceStatusLabel(1, null, 2_000, 4_000)).toBe("Waiting for sample");
  });
});
