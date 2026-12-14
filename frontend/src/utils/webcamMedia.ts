export type GetUserMedia = (constraints: MediaStreamConstraints) => Promise<MediaStream>;

export function webcamPermissionError(reason: unknown): string | null {
  if (reason instanceof DOMException && reason.name === "NotAllowedError") {
    return "Camera permission was denied. Voice practice can continue without webcam monitoring.";
  }
  if (reason instanceof DOMException && reason.name === "NotFoundError") {
    return "No camera was found. Voice practice can continue without webcam monitoring.";
  }
  return null;
}

export async function requestWebcamStream(
  getUserMedia?: GetUserMedia,
): Promise<MediaStream> {
  const request = getUserMedia ?? (
    typeof navigator !== "undefined" && navigator.mediaDevices?.getUserMedia
      ? (constraints: MediaStreamConstraints) => navigator.mediaDevices.getUserMedia(constraints)
      : undefined
  );
  if (!request) {
    throw new Error("Camera access requires a supported browser and a secure connection.");
  }
  return request({
    audio: false,
    video: { width: { ideal: 320, max: 640 }, height: { ideal: 240, max: 480 }, facingMode: "user" },
  });
}

export function stopWebcamStream(stream: MediaStream | null): void {
  stream?.getTracks().forEach((track) => track.stop());
}

export async function captureLowResolutionJpeg(
  video: HTMLVideoElement,
  createCanvas: () => HTMLCanvasElement = () => document.createElement("canvas"),
): Promise<Blob> {
  if (video.readyState < 2 || !video.videoWidth || !video.videoHeight) {
    throw new Error("The camera is still starting. Try again in a moment.");
  }
  const maxWidth = 320;
  const ratio = Math.min(1, maxWidth / video.videoWidth);
  const canvas = createCanvas();
  canvas.width = Math.max(1, Math.round(video.videoWidth * ratio));
  canvas.height = Math.max(1, Math.round(video.videoHeight * ratio));
  const context = canvas.getContext("2d", { alpha: false });
  if (!context) throw new Error("The browser could not prepare a camera sample.");
  context.drawImage(video, 0, 0, canvas.width, canvas.height);
  return new Promise((resolve, reject) => {
    canvas.toBlob((blob) => {
      if (blob) resolve(blob);
      else reject(new Error("The browser could not encode a camera sample."));
    }, "image/jpeg", 0.65);
  });
}
