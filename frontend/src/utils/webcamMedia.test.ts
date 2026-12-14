import { describe, expect, it, vi } from "vitest";
import {
  captureLowResolutionJpeg,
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
      video: { width: { ideal: 320, max: 640 }, height: { ideal: 240, max: 480 }, facingMode: "user" },
    });
  });

  it("stops every webcam track when monitoring is stopped", () => {
    const tracks = [{ stop: vi.fn() }, { stop: vi.fn() }];
    stopWebcamStream({ getTracks: () => tracks } as unknown as MediaStream);
    tracks.forEach((track) => expect(track.stop).toHaveBeenCalledOnce());
  });

  it("creates a bounded low-resolution JPEG sample", async () => {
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
    expect(encodedWidth).toBe(320);
    expect(drawImage).toHaveBeenCalledOnce();
  });
});
