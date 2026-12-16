import { useCallback, useEffect, useRef, useState } from "react";
import { AudioLines, Check, LoaderCircle, Mic, MicOff, PhoneOff, Radio, ShieldAlert } from "lucide-react";
import { PipecatClient } from "@pipecat-ai/client-js";
import { PipecatClientAudio, PipecatClientProvider } from "@pipecat-ai/client-react";
import { SmallWebRTCTransport } from "@pipecat-ai/small-webrtc-transport";
import { Link, useParams } from "react-router-dom";
import { getInterview, getInterviewQuestions, getLiveInterviewState, nextLiveQuestion } from "../api/interviews";
import { discardVoiceSession, endInterview, endVoiceSession, startVoiceSession } from "../api/voice";
import { TOKEN_STORAGE_KEY } from "../api/client";
import { Alert, Button, LoadingState } from "../components/common/ui";
import type { Interview, LiveInterviewState, LiveInterviewStage } from "../types/api";
import { getErrorMessage } from "../utils/errors";
import { mapTransportState, type VoiceUiStatus } from "../utils/voiceStatus";
import { isInterviewClosed, shouldFinishLiveSession } from "../utils/liveCompletion";
import {
  createLatestRequestGate,
  followupFromMessage,
  followupToShow,
  isQuestionChangedMessage,
  livePollIntervalMs,
  sameLiveState,
  type SpokenFollowup,
} from "../utils/liveQuestionSync";
import WebcamMonitoringPanel, { type WebcamMonitoringPanelHandle } from "../components/interview/WebcamMonitoringPanel";

const API_ORIGIN = (import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000").replace(/\/$/, "");
const STAGE_LABELS: Record<LiveInterviewStage, string> = {
  introduction: "Introduction",
  resume_based: "Resume questions",
  behavioural: "Behavioural questions",
  technical_job_related: "Technical and role questions",
  candidate_questions: "Your questions",
  closing: "Closing",
};

function formatDuration(seconds: number): string {
  const minutes = Math.floor(seconds / 60).toString().padStart(2, "0");
  const remainder = (seconds % 60).toString().padStart(2, "0");
  return `${minutes}:${remainder}`;
}

export default function LiveInterviewPlaceholder() {
  const { interviewId = "" } = useParams();
  const [interview, setInterview] = useState<Interview | null>(null);
  const [questionCount, setQuestionCount] = useState(0);
  const [liveState, setLiveState] = useState<LiveInterviewState | null>(null);
  const [spokenFollowup, setSpokenFollowup] = useState<SpokenFollowup | null>(null);
  const [clockNow, setClockNow] = useState(() => Date.now());
  const [loading, setLoading] = useState(true);
  const [starting, setStarting] = useState(false);
  const [ending, setEnding] = useState(false);
  const [error, setError] = useState("");
  const [status, setStatus] = useState<VoiceUiStatus>("idle");
  const [sessionId, setSessionId] = useState("");
  const [client, setClient] = useState<PipecatClient | null>(null);
  const [micEnabled, setMicEnabled] = useState(true);
  const [lastCandidateTranscript, setLastCandidateTranscript] = useState("");
  const [botSpeaking, setBotSpeaking] = useState(false);
  const [botInterrupted, setBotInterrupted] = useState(false);
  const [micLevel, setMicLevel] = useState(0);
  const [closedByInterviewer, setClosedByInterviewer] = useState(false);
  const clientRef = useRef<PipecatClient | null>(null);
  const webcamPanelRef = useRef<WebcamMonitoringPanelHandle | null>(null);
  // Read by the polling timer, which must not use a stale session id.
  const sessionIdRef = useRef("");
  // Set once the page starts shutting the interview down, so it happens once.
  const finishingRef = useRef(false);
  // Only the newest live-state response is shown (polls and server pushes overlap).
  const stateGateRef = useRef(createLatestRequestGate());
  const statusRef = useRef<VoiceUiStatus>("idle");
  useEffect(() => { statusRef.current = status; }, [status]);

  // The backend completes the interview by itself after the closing remarks.
  // Turn off the microphone, webcam and voice connection to match.
  const finishAfterServerClosed = useCallback(async () => {
    if (finishingRef.current) return;
    finishingRef.current = true;
    const pcClient = clientRef.current;
    clientRef.current = null;
    try { pcClient?.enableMic(false); } catch { /* Already disconnected. */ }
    await webcamPanelRef.current?.stop();
    // Disconnecting stops the microphone tracks sent to the interviewer.
    try { await pcClient?.disconnect(); } catch { /* Transport already closed. */ }
    if (sessionIdRef.current) {
      // Releases the server's voice resources; the interview is already completed.
      try { await endVoiceSession(sessionIdRef.current, "completed"); } catch { /* Already released. */ }
    }
    setClient(null);
    setMicEnabled(false);
    setBotSpeaking(false);
    setClosedByInterviewer(true);
    setStatus("ended");
  }, []);

  useEffect(() => {
    let active = true;
    Promise.all([getInterview(interviewId), getInterviewQuestions(interviewId), getLiveInterviewState(interviewId)])
      .then(([item, questionList, state]) => {
        if (!active) return;
        setInterview(item);
        setQuestionCount(questionList.questions.length);
        setLiveState(state);
        if (isInterviewClosed(state.status)) {
          finishingRef.current = true;
          setStatus("ended");
        }
      })
      .catch((reason: unknown) => { if (active) setError(getErrorMessage(reason)); })
      .finally(() => { if (active) setLoading(false); });
    return () => {
      active = false;
      void clientRef.current?.disconnect();
    };
  }, [interviewId]);

  useEffect(() => {
    const timer = window.setInterval(() => setClockNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);

  // Re-read the question from the backend. The page never advances the
  // question itself: it shows exactly what the backend has saved.
  const refreshLiveState = useCallback(async (turnId?: string) => {
    const request = stateGateRef.current.begin();
    try {
      const state = await getLiveInterviewState(interviewId);
      if (!stateGateRef.current.isLatest(request)) return;
      setLiveState((previous) => {
        if (sameLiveState(previous, state)) return previous;
        if (turnId && previous?.current_question?.question_text !== state.current_question?.question_text) {
          // Matches the backend's "voice_timing turn=<id>" log lines.
          console.info(`voice_timing turn=${turnId} stage=question_displayed`);
        }
        return state;
      });
      if (shouldFinishLiveSession(state.status, statusRef.current)) void finishAfterServerClosed();
    } catch {
      // The next poll or server message tries again.
    }
  }, [interviewId, finishAfterServerClosed]);

  useEffect(() => {
    if (!interviewId || status === "ended") return;
    // A fallback: while connected, the server announces each new question.
    const poll = window.setInterval(() => { void refreshLiveState(); }, livePollIntervalMs(status));
    return () => window.clearInterval(poll);
  }, [interviewId, status, refreshLiveState]);

  const start = async () => {
    setError("");
    setStarting(true);
    setStatus("starting");
    let createdSessionId = "";
    try {
      if (!navigator.mediaDevices?.getUserMedia) {
        throw new Error("Microphone access requires a supported browser and a secure connection.");
      }
      const permissionStream = await navigator.mediaDevices.getUserMedia({ audio: true });
      permissionStream.getTracks().forEach((track) => track.stop());

      const activeState = await nextLiveQuestion(interviewId);
      stateGateRef.current.begin(); // Any poll still in flight is now older.
      setLiveState(activeState);
      const voiceSession = await startVoiceSession(interviewId);
      createdSessionId = voiceSession.session_id;
      sessionIdRef.current = createdSessionId;
      setSessionId(createdSessionId);
      const token = sessionStorage.getItem(TOKEN_STORAGE_KEY);
      if (!token) throw new Error("Your login session expired. Sign in again to start voice practice.");

      const pcClient = new PipecatClient({
        transport: new SmallWebRTCTransport({ iceServers: voiceSession.ice_servers }),
        enableMic: true,
        enableCam: false,
        callbacks: {
          onTransportStateChanged: (nextState) => {
            setStatus((current) => mapTransportState(nextState, current));
          },
          onDisconnected: () => {
            setMicEnabled(false);
            setStatus((current) => current === "ended" ? current : "disconnected");
          },
          onError: () => setError("The voice connection reported an error. You can reconnect or end this interview."),
          onDeviceError: (deviceError) => {
            setError(deviceError.message || "The microphone is unavailable. Check your browser permissions and try again.");
          },
          onMediaStateChanged: (mediaState) => setMicEnabled(Boolean(mediaState.mic)),
          onClientUserAudioLevel: (level) => setMicLevel(level),
          onUserInput: (input) => {
            if (input.input_type === "transcription" && input.final && input.text.trim()) {
              setLastCandidateTranscript(input.text.trim());
            }
          },
          onBotOutput: () => setBotInterrupted(false),
          onBotStartedSpeaking: () => setBotSpeaking(true),
          onBotStoppedSpeaking: () => setBotSpeaking(false),
          onServerMessage: (data: unknown) => {
            // Sent when the interviewer starts speaking a new question.
            if (isQuestionChangedMessage(data)) {
              setSpokenFollowup(followupFromMessage(data));
              void refreshLiveState(data.turn_id);
            }
          },
          onBotInterrupted: () => {
            setBotSpeaking(false);
            setBotInterrupted(true);
          },
        },
      });
      clientRef.current = pcClient;
      setClient(pcClient);
      setStatus("connecting");
      await pcClient.connect({
        webrtcRequestParams: {
          endpoint: new URL(voiceSession.offer_url, API_ORIGIN),
          headers: new Headers({ Authorization: `Bearer ${token}` }),
        },
      });
      setMicEnabled(pcClient.isMicEnabled);
      setStatus("connected");
    } catch (reason) {
      const message = reason instanceof DOMException && reason.name === "NotAllowedError"
        ? "Microphone permission was denied. Allow microphone access in your browser, then try again."
        : getErrorMessage(reason, "The voice interview could not be started.");
      setError(message);
      setStatus("failed");
      if (createdSessionId) {
        try { await discardVoiceSession(createdSessionId); } catch { /* Signaling may already have cleaned up. */ }
      }
      await clientRef.current?.disconnect();
      clientRef.current = null;
      setClient(null);
      sessionIdRef.current = "";
      setSessionId("");
    } finally {
      setStarting(false);
    }
  };

  const toggleMic = () => {
    const current = clientRef.current;
    if (!current) return;
    const enabled = !current.isMicEnabled;
    current.enableMic(enabled);
    setMicEnabled(enabled);
  };

  const end = async () => {
    finishingRef.current = true;
    setEnding(true);
    setError("");
    try {
      await webcamPanelRef.current?.stop();
      await clientRef.current?.disconnect();
      if (sessionId) await endVoiceSession(sessionId, "completed");
      else await endInterview(interviewId, "completed");
      stateGateRef.current.begin();
      setLiveState(await getLiveInterviewState(interviewId));
      clientRef.current = null;
      setClient(null);
      setStatus("ended");
      setMicEnabled(false);
    } catch (reason) {
      finishingRef.current = false;
      setError(getErrorMessage(reason, "The interview could not be ended cleanly."));
    } finally {
      setEnding(false);
    }
  };

  const statusLabel: Record<VoiceUiStatus, string> = {
    idle: "Ready to connect",
    starting: "Requesting microphone",
    connecting: "Connecting to interviewer",
    connected: "Connected",
    disconnected: "Connection lost",
    failed: "Connection failed",
    ended: "Interview ended",
  };
  const duration = liveState?.started_at
    ? Math.max(0, Math.floor((clockNow - Date.parse(liveState.started_at)) / 1000))
    : 0;

  if (loading) return <LoadingState label="Loading interview…" />;
  if (!interview && !error) return null;

  return <div className="mx-auto max-w-3xl py-5 sm:py-10">
    <Link to={`/interviews/${interviewId}/prepare`} className="text-sm font-medium text-slate-500 hover:text-slate-900">← Back to preparation</Link>
    <section className="mt-6 overflow-hidden rounded-3xl border border-slate-200 bg-white shadow-sm">
      <div className="bg-[#102b32] px-6 py-8 text-white sm:px-10 sm:py-10">
        <div className="flex items-center gap-3 text-teal-200"><AudioLines size={22} /><span className="text-xs font-bold uppercase tracking-[0.17em]">Live interview</span></div>
        <h1 className="mt-4 text-3xl font-semibold tracking-tight">{interview?.target_role || "Interview practice"}</h1>
        <p className="mt-2 max-w-xl text-sm leading-6 text-teal-50/70">Pipecat voice practice using the saved interview questions and the resume linked to this session.</p>
      </div>
      <div className="space-y-6 p-6 sm:p-10">
        {error && <Alert>{error}</Alert>}
        {questionCount === 0 && <Alert tone="info">This interview has no saved questions. Return to preparation and generate the question set before starting voice practice.</Alert>}
        {liveState && <section aria-live="polite" className="rounded-2xl border border-teal-100 bg-teal-50/60 p-5 sm:p-6">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div><p className="text-xs font-bold uppercase tracking-wide text-teal-800">{STAGE_LABELS[liveState.stage]}</p><p className="mt-1 text-sm text-slate-600">Question {Math.min(liveState.questions_asked, liveState.total_questions)} of {liveState.total_questions}</p></div>
            <div className="text-right"><p className="text-xs font-semibold uppercase tracking-wide text-slate-400">Duration</p><p className="mt-1 font-mono text-sm font-semibold text-slate-800">{formatDuration(duration)}</p></div>
          </div>
          <div className="mt-4 h-2 overflow-hidden rounded-full bg-teal-100"><div className="h-full rounded-full bg-teal-700 transition-all" style={{ width: `${liveState.total_questions ? Math.min(100, (liveState.questions_asked / liveState.total_questions) * 100) : 0}%` }} /></div>
          <p className="mt-4 text-xs font-semibold uppercase tracking-wide text-slate-400">Current question</p>
          <p className="mt-2 text-base leading-7 text-slate-800">{liveState.current_question?.question_text ?? "The current question will appear when the voice session starts."}</p>
          {liveState.followup_count > 0 && (() => {
            const followup = followupToShow(liveState, spokenFollowup);
            return <div className="mt-3 rounded-xl border border-teal-200 bg-white/70 px-4 py-3">
              <p className="text-xs font-semibold uppercase tracking-wide text-teal-800">Follow-up {liveState.followup_count} of 2</p>
              {followup && <p className="mt-1 text-base leading-7 text-slate-800">{followup}</p>}
            </div>;
          })()}
        </section>}
        <div className="flex flex-col items-center rounded-2xl border border-slate-200 bg-slate-50 px-5 py-9 text-center">
          <div className={`grid h-16 w-16 place-items-center rounded-2xl ${status === "connected" ? "bg-emerald-100 text-emerald-700" : "bg-white text-slate-500 shadow-sm"}`}>
            {starting || status === "connecting" ? <LoaderCircle size={27} className="animate-spin" /> : status === "connected" ? <Check size={27} /> : status === "failed" ? <ShieldAlert size={27} /> : <Radio size={27} />}
          </div>
          <p className="mt-4 text-lg font-semibold text-slate-900" role="status">{statusLabel[status]}</p>
          <p className="mt-1 text-sm text-slate-500">{status === "connected" ? "Your microphone is connected to the Pipecat interviewer." : "Your microphone stays off until you start the interview."}</p>
          {status === "connected" && <p className="mt-3 inline-flex items-center gap-2 text-xs font-medium text-slate-600"><span className={`h-2 w-2 rounded-full ${micEnabled ? "bg-emerald-500" : "bg-amber-500"}`} />Microphone {micEnabled ? "on" : "muted"} · {botSpeaking ? "Interviewer speaking" : "Listening"} · input {Math.round(micLevel * 100)}%</p>}
        </div>
        {lastCandidateTranscript && <p className="rounded-xl bg-slate-50 px-4 py-3 text-sm text-slate-700" aria-live="polite"><span className="font-semibold">Last answer heard:</span> {lastCandidateTranscript}</p>}
        {botInterrupted && <Alert tone="info">The interviewer was interrupted. Continue speaking or wait for the next response.</Alert>}
        {closedByInterviewer && <Alert tone="info">The interviewer has completed this interview. Your microphone and camera are now off.</Alert>}
        {status === "disconnected" && <Alert tone="info">The voice connection ended, but the interview remains in progress. Reconnect to continue, or end the interview explicitly.</Alert>}
        <div className="flex flex-wrap justify-center gap-3">
          {status !== "connected" && status !== "ended" && <Button onClick={start} busy={starting} disabled={questionCount === 0 || ending || status === "connecting"}>
            {status === "disconnected" || status === "failed" ? "Reconnect" : "Start interview"}
          </Button>}
          {status === "connected" && <Button variant="secondary" onClick={toggleMic} disabled={ending}>
            {micEnabled ? <><MicOff size={16} />Mute microphone</> : <><Mic size={16} />Unmute microphone</>}
          </Button>}
          {(sessionId || status === "connected") && status !== "ended" && <Button variant="danger" onClick={end} busy={ending}>
            <PhoneOff size={16} />End interview
          </Button>}
          {status === "ended" && <Link to={`/interviews/${interviewId}`} className="inline-flex min-h-11 items-center rounded-xl border border-slate-200 px-4 py-2.5 text-sm font-semibold text-slate-700 hover:bg-slate-50">View interview summary</Link>}
        </div>
        <WebcamMonitoringPanel
          ref={webcamPanelRef}
          interviewId={interviewId}
          disabled={ending || status === "ended"}
        />
      </div>
    </section>
    {client && <PipecatClientProvider client={client}><PipecatClientAudio /></PipecatClientProvider>}
  </div>;
}
