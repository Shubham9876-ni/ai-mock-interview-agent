import { forwardRef, useCallback, useEffect, useImperativeHandle, useRef, useState } from "react";
import { Camera, CameraOff, Eye, LoaderCircle, ShieldCheck, Users } from "lucide-react";
import {
  getWebcamClientSessionId,
  startWebcamMonitoring,
  stopWebcamMonitoring,
  submitWebcamFrame,
} from "../../api/webcam";
import type { WebcamStats } from "../../api/webcam";
import { Alert, Button } from "../common/ui";
import {
  captureLowResolutionJpeg,
  requestWebcamStream,
  stopWebcamStream,
  webcamPermissionError,
} from "../../utils/webcamMedia";
import { getErrorMessage } from "../../utils/errors";

const SAMPLE_INTERVAL_MS = 2_000;

export interface WebcamMonitoringPanelHandle {
  stop: () => Promise<void>;
}

interface Props {
  interviewId: string;
  disabled?: boolean;
}

function formatSeconds(seconds: number): string {
  const safeSeconds = Math.floor(Math.max(0, seconds));
  return `${Math.floor(safeSeconds / 60)}:${(safeSeconds % 60).toString().padStart(2, "0")}`;
}

const WebcamMonitoringPanel = forwardRef<WebcamMonitoringPanelHandle, Props>(function WebcamMonitoringPanel(
  { interviewId, disabled = false },
  ref,
) {
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const timerRef = useRef<number | null>(null);
  const processingRef = useRef(false);
  const startRequestedStopRef = useRef(false);
  const serverActiveRef = useRef(false);
  const sessionIdRef = useRef("");
  const [active, setActive] = useState(false);
  const [starting, setStarting] = useState(false);
  const [stats, setStats] = useState<WebcamStats | null>(null);
  const [error, setError] = useState("");

  const clearCamera = useCallback(() => {
    if (timerRef.current !== null) window.clearInterval(timerRef.current);
    timerRef.current = null;
    stopWebcamStream(streamRef.current);
    streamRef.current = null;
    if (videoRef.current) videoRef.current.srcObject = null;
    setActive(false);
  }, []);

  const stop = useCallback(async () => {
    startRequestedStopRef.current = true;
    clearCamera();
    const sessionId = sessionIdRef.current;
    if (!sessionId || !serverActiveRef.current) return;
    serverActiveRef.current = false;
    try {
      setStats(await stopWebcamMonitoring(sessionId));
    } catch (reason) {
      setError(getErrorMessage(reason, "The camera stopped locally; the server could not confirm cleanup."));
    }
  }, [clearCamera]);

  useImperativeHandle(ref, () => ({ stop }), [stop]);

  useEffect(() => () => {
    startRequestedStopRef.current = true;
    if (timerRef.current !== null) window.clearInterval(timerRef.current);
    stopWebcamStream(streamRef.current);
    streamRef.current = null;
    if (serverActiveRef.current && sessionIdRef.current) {
      const sessionId = sessionIdRef.current;
      serverActiveRef.current = false;
      void stopWebcamMonitoring(sessionId).catch(() => undefined);
    }
  }, []);

  const sample = useCallback(async () => {
    if (processingRef.current || !videoRef.current || !sessionIdRef.current) return;
    processingRef.current = true;
    try {
      const frame = await captureLowResolutionJpeg(videoRef.current);
      const nextStats = await submitWebcamFrame(sessionIdRef.current, frame);
      setStats(nextStats);
      setError("");
    } catch (reason) {
      setError(getErrorMessage(reason, "A webcam sample could not be analyzed. Monitoring can be stopped at any time."));
    } finally {
      processingRef.current = false;
    }
  }, []);

  const start = async () => {
    setError("");
    setStarting(true);
    startRequestedStopRef.current = false;
    let stream: MediaStream | null = null;
    try {
      stream = await requestWebcamStream();
      if (startRequestedStopRef.current) {
        stopWebcamStream(stream);
        return;
      }
      streamRef.current = stream;
      if (!videoRef.current) throw new Error("The webcam preview is not available.");
      videoRef.current.srcObject = stream;
      await videoRef.current.play();
      const monitoring = await startWebcamMonitoring(
        interviewId,
        getWebcamClientSessionId(interviewId),
      );
      sessionIdRef.current = monitoring.session_id;
      serverActiveRef.current = monitoring.status === "active";
      setStats(monitoring);
      if (startRequestedStopRef.current) {
        await stop();
        return;
      }
      setActive(true);
      timerRef.current = window.setInterval(() => void sample(), SAMPLE_INTERVAL_MS);
      void sample();
    } catch (reason) {
      if (stream && stream !== streamRef.current) stopWebcamStream(stream);
      clearCamera();
      if (serverActiveRef.current && sessionIdRef.current) {
        const sessionId = sessionIdRef.current;
        serverActiveRef.current = false;
        try { setStats(await stopWebcamMonitoring(sessionId)); } catch { /* Local camera cleanup still succeeded. */ }
      }
      setError(webcamPermissionError(reason) ?? getErrorMessage(reason, "The webcam could not be started. Voice practice is unaffected."));
    } finally {
      setStarting(false);
    }
  };

  return <section className="rounded-2xl border border-slate-200 bg-white p-5 sm:p-6" aria-labelledby="webcam-heading">
    <div className="flex flex-wrap items-start justify-between gap-4">
      <div>
        <div className="flex items-center gap-2 text-slate-900"><Camera size={19} /><h2 id="webcam-heading" className="text-lg font-semibold">Optional webcam monitoring</h2></div>
        <p className="mt-2 max-w-2xl text-sm leading-6 text-slate-600">
          If enabled, a low-resolution image sample is sent about every two seconds for face count and approximate head direction. The server analyzes each sample in memory and discards it; only numerical totals and event times are saved. These are objective observations and are not used to assess personality, honesty, confidence, or employability. Webcam monitoring is separate from voice and can stay off.
        </p>
      </div>
      <span className={`inline-flex items-center gap-2 rounded-full px-3 py-1.5 text-xs font-semibold ${active ? "bg-emerald-50 text-emerald-700" : "bg-slate-100 text-slate-600"}`} role="status">
        <span className={`h-2 w-2 rounded-full ${active ? "animate-pulse bg-emerald-500" : "bg-slate-400"}`} />
        {active ? "Monitoring on" : stats?.status === "stopped" ? "Monitoring off" : "Camera off"}
      </span>
    </div>

    {error && <div className="mt-4"><Alert>{error}</Alert></div>}

    <div className="mt-5 grid gap-5 md:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
      <div className="relative aspect-video overflow-hidden rounded-xl bg-slate-950">
        <video ref={videoRef} autoPlay muted playsInline className="h-full w-full object-cover [transform:scaleX(-1)]" aria-label="Candidate webcam preview" />
        {!active && <div className="absolute inset-0 flex items-center justify-center gap-2 text-sm text-slate-300"><CameraOff size={18} />Camera preview is off</div>}
      </div>
      <div className="space-y-3 text-sm">
        <div className="flex items-center justify-between gap-3"><span className="text-slate-500">Face status</span><span className="font-medium text-slate-800">{stats?.face_count == null ? "Waiting for sample" : stats.face_count === 0 ? "No face detected" : "Face detected"}</span></div>
        <div className="flex items-center justify-between gap-3"><span className="flex items-center gap-1.5 text-slate-500"><Users size={15} />Multiple faces</span><span className="font-medium text-slate-800">{stats?.face_count != null && stats.face_count > 1 ? "Observed" : "Not observed"}</span></div>
        <div className="flex items-center justify-between gap-3"><span className="text-slate-500">Approximate head direction</span><span className="font-medium capitalize text-slate-800">{stats?.head_direction ?? "Unknown"}</span></div>
        <div className="flex items-center justify-between gap-3"><span className="flex items-center gap-1.5 text-slate-500"><Eye size={15} />Looking-away duration</span><span className="font-medium text-slate-800">{formatSeconds(stats?.looking_away_duration_seconds ?? 0)}</span></div>
        <div className="flex items-center justify-between gap-3"><span className="text-slate-500">Monitoring duration</span><span className="font-medium text-slate-800">{formatSeconds(stats?.monitoring_duration_seconds ?? 0)}</span></div>
        <div className="flex items-center justify-between gap-3"><span className="text-slate-500">Face / no-face observed</span><span className="font-medium text-slate-800">{formatSeconds(stats?.face_detected_seconds ?? 0)} / {formatSeconds(stats?.no_face_seconds ?? 0)}</span></div>
        <div className="flex items-center justify-between gap-3"><span className="text-slate-500">Multiple-face events</span><span className="font-medium text-slate-800">{stats?.multiple_face_event_count ?? 0}</span></div>
        <p className="flex items-start gap-2 pt-1 text-xs leading-5 text-slate-500"><ShieldCheck size={15} className="mt-0.5 shrink-0" />Metrics are approximate and based on sampled frames. Short natural movements are ignored.</p>
      </div>
    </div>

    <div className="mt-5 flex justify-end">
      {active ? <Button variant="secondary" onClick={() => void stop()} disabled={disabled}><CameraOff size={16} />Stop monitoring</Button> : <Button variant="secondary" onClick={() => void start()} busy={starting} disabled={disabled || starting}><Camera size={16} />{starting ? <><LoaderCircle size={16} className="animate-spin" />Starting webcam</> : "Allow camera and start"}</Button>}
    </div>
  </section>;
});

export default WebcamMonitoringPanel;
