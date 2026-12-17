import { useCallback, useEffect, useState } from "react";
import { ArrowLeft, CalendarDays, Camera, Check, Clock3, FileText, Trash2 } from "lucide-react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  deleteInterview,
  evaluateInterview,
  getInterview,
  getInterviewEvaluation,
  getInterviewQuestions,
  listInterviewAnswers,
  saveInterviewAnswer,
  updateInterviewStatus,
} from "../api/interviews";
import { Alert, Button, LoadingState, PageHeading, StatusBadge } from "../components/common/ui";
import { QuestionCard } from "../components/interview/QuestionCard";
import { getWebcamStats } from "../api/webcam";
import type { WebcamStats } from "../api/webcam";
import { formatDuration, summarizeWebcam } from "../utils/webcamReport";
import type { Interview, InterviewAnswer, InterviewEvaluation, PersistedQuestion } from "../types/api";
import { formatDate, getErrorMessage } from "../utils/errors";

export default function InterviewDetails() {
  const { interviewId = "" } = useParams();
  const navigate = useNavigate();
  const [interview, setInterview] = useState<Interview | null>(null);
  const [questions, setQuestions] = useState<PersistedQuestion[]>([]);
  const [answers, setAnswers] = useState<InterviewAnswer[]>([]);
  const [evaluation, setEvaluation] = useState<InterviewEvaluation | null>(null);
  // undefined: still loading or failed to load; null: webcam monitoring was not used.
  const [webcam, setWebcam] = useState<WebcamStats | null | undefined>(undefined);
  const [answerDrafts, setAnswerDrafts] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [evaluating, setEvaluating] = useState(false);

  const refresh = useCallback(() => Promise.all([
      getInterview(interviewId),
      getInterviewQuestions(interviewId),
      listInterviewAnswers(interviewId),
      getInterviewEvaluation(interviewId).catch(() => null),
      getWebcamStats(interviewId).catch(() => undefined),
    ]), [interviewId]);
  useEffect(() => {
    let active = true;
    refresh().then(([item, list, savedAnswers, report, webcamStats]) => {
      if (!active) return;
      setInterview(item);
      setQuestions(list.questions);
      setAnswers(savedAnswers);
      setEvaluation(report);
      setWebcam(webcamStats);
    }).catch((reason) => { if (active) setError(getErrorMessage(reason)); }).finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [refresh]);

  const updateStatus = async (status: Interview["status"]) => {
    setSaving(true); setError("");
    try { setInterview(await updateInterviewStatus(interviewId, status)); }
    catch (reason) { setError(getErrorMessage(reason)); }
    finally { setSaving(false); }
  };

  const remove = async () => {
    if (!window.confirm("Delete this interview and its saved questions? This cannot be undone.")) return;
    setSaving(true); setError("");
    try { await deleteInterview(interviewId); navigate("/dashboard", { replace: true }); }
    catch (reason) { setError(getErrorMessage(reason)); setSaving(false); }
  };

  const submitAnswer = async (questionId: string) => {
    const answerText = answerDrafts[questionId]?.trim();
    if (!answerText) return;
    setSaving(true); setError("");
    try {
      const saved = await saveInterviewAnswer(interviewId, { question_id: questionId, answer_text: answerText });
      setAnswers((current) => [...current, saved]);
      setAnswerDrafts((current) => ({ ...current, [questionId]: "" }));
    } catch (reason) { setError(getErrorMessage(reason)); }
    finally { setSaving(false); }
  };

  const runEvaluation = async () => {
    setEvaluating(true); setError("");
    try { setEvaluation(await evaluateInterview(interviewId)); }
    catch (reason) { setError(getErrorMessage(reason)); }
    finally { setEvaluating(false); }
  };

  if (loading) return <LoadingState label="Loading interview details…" />;
  if (!interview) return <div className="space-y-4"><Link to="/dashboard" className="inline-flex items-center gap-2 text-sm text-slate-500"><ArrowLeft size={16} />Overview</Link><Alert>{error || "Interview not found."}</Alert></div>;

  return <>
    <Link to="/dashboard" className="mb-5 inline-flex items-center gap-2 text-sm font-medium text-slate-500 hover:text-slate-900"><ArrowLeft size={16} />Back to overview</Link>
    <PageHeading eyebrow="Interview session" title={interview.target_role || "Role not identified"} description="Session details, status, and the questions saved for this preparation." action={<StatusBadge status={interview.status} />} />
    {error && <div className="mb-6"><Alert>{error}</Alert></div>}
    <div className="grid gap-5 xl:grid-cols-[minmax(0,1fr)_300px]">
      <div className="space-y-6">
        <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm sm:p-7"><h2 className="font-semibold text-slate-900">Session information</h2><div className="mt-5 grid gap-5 sm:grid-cols-2"><Info label="Created" icon={<CalendarDays size={15} />} value={formatDate(interview.created_at)} /><Info label="Status" icon={<Clock3 size={15} />} value={interview.status.replaceAll("_", " ")} /><Info label="Started" icon={<Clock3 size={15} />} value={interview.started_at ? formatDate(interview.started_at) : "Not started"} /><Info label="Document" icon={<FileText size={15} />} value={interview.document_id ? "Resume attached" : "No document attached"} /></div></section>
        <section>
          <div className="mb-4 flex items-end justify-between">
            <div><h2 className="text-xl font-semibold text-slate-900">Saved questions</h2><p className="mt-1 text-sm text-slate-500">{questions.length} question{questions.length === 1 ? "" : "s"} stored with this interview</p></div>
            <Link to={`/interviews/${interviewId}/prepare`} className="text-sm font-semibold text-teal-800 hover:text-teal-950">Preparation view</Link>
          </div>
          {questions.length ? <div className="space-y-4">{questions.map((question, index) => <div key={question.id} className="rounded-2xl border border-slate-200 bg-white p-4 sm:p-5">
            <QuestionCard question={question} index={index} />
            {answers.filter((answer) => answer.question_id === question.id).map((answer) => <p key={answer.id} className="mt-4 whitespace-pre-wrap rounded-xl bg-slate-50 p-3 text-sm leading-6 text-slate-700">{answer.answer_text}</p>)}
            {interview.status === "in_progress" && <div className="mt-4 space-y-3"><label className="block"><span className="mb-2 block text-xs font-semibold text-slate-600">Save a typed or transcribed answer</span><textarea rows={3} value={answerDrafts[question.id] ?? ""} onChange={(event) => setAnswerDrafts((current) => ({ ...current, [question.id]: event.target.value }))} className="form-input resize-y" maxLength={20000} /></label><Button variant="secondary" busy={saving} disabled={saving || !(answerDrafts[question.id] ?? "").trim()} onClick={() => submitAnswer(question.id)}>Save answer</Button></div>}
          </div>)}</div> : <div className="rounded-2xl border border-dashed border-slate-300 bg-white p-8 text-center"><p className="font-semibold text-slate-800">No saved questions</p><p className="mt-1 text-sm text-slate-500">This interview has not persisted a generated question set.</p><Link to="/interviews/new" className="mt-4 inline-block text-sm font-semibold text-teal-800">Create a new preparation</Link></div>}
        </section>
        {interview.status === "completed" && <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm sm:p-7">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 className="font-semibold text-slate-900">Interview evaluation</h2>
              <p className="mt-1 text-sm text-slate-500">Practice feedback based only on saved questions and answers.</p>
              <p className="mt-1 text-xs font-medium text-teal-800">{evaluation ? "Report saved" : "Not evaluated"}</p>
            </div>
            <Button onClick={runEvaluation} busy={evaluating} disabled={evaluating || answers.length === 0 || evaluation?.evaluation_data.rubric_version === "a9-v2"}>
              {evaluation ? "Update report" : "Generate report"}
            </Button>
          </div>
          {evaluation?.evaluation_data.rubric_version === "a9-v2" && <EvaluationReportPanel evaluation={evaluation} webcam={webcam} />}
          {evaluation && evaluation.evaluation_data.rubric_version !== "a9-v2" && <div className="mt-4 rounded-xl border border-amber-200 bg-amber-50 p-4 text-sm leading-6 text-amber-950">This saved report uses the previous per-answer scoring format and may count multiple turns for one question separately. Generate an updated report to consolidate each question and refresh candidate and role details.</div>}
          {!evaluation && answers.length === 0 && <p className="mt-4 text-sm text-slate-500">Save at least one answer before requesting an evaluation.</p>}
        </section>}
      </div>
      <aside className="space-y-4"><section className="rounded-2xl border border-slate-200 bg-white p-5"><h2 className="font-semibold text-slate-900">Update session</h2><p className="mt-1 text-xs leading-5 text-slate-500">Only valid backend status transitions are available.</p><div className="mt-4 flex flex-wrap gap-2">{interview.status === "created" && <><Button variant="secondary" busy={saving} onClick={() => updateStatus("in_progress")}><Check size={15} />Mark in progress</Button><Button variant="ghost" disabled={saving} onClick={() => updateStatus("cancelled")}>Cancel session</Button></>}{interview.status === "in_progress" && <><Button busy={saving} onClick={() => updateStatus("completed")}><Check size={15} />Mark completed</Button><Button variant="ghost" disabled={saving} onClick={() => updateStatus("cancelled")}>Cancel session</Button></>}{(interview.status === "completed" || interview.status === "cancelled") && <p className="text-sm text-slate-500">This session is closed. Its status cannot be changed.</p>}</div></section>
        <section className="rounded-2xl border border-slate-200 bg-white p-5"><h2 className="font-semibold text-slate-900">Job description</h2><p className="mt-3 max-h-72 overflow-y-auto whitespace-pre-wrap text-sm leading-6 text-slate-600">{interview.job_description}</p></section>
        <Button variant="danger" busy={saving} onClick={remove} className="w-full"><Trash2 size={16} />Delete interview</Button>
      </aside>
    </div>
  </>;
}

const CRITERION_LABELS = {
  relevance: "Relevance",
  technical_accuracy: "Technical accuracy",
  clarity_and_structure: "Clarity and structure",
  specificity_and_examples: "Specificity and examples",
  communication_quality: "Communication quality",
} as const;

function EvaluationReportPanel({ evaluation, webcam }: { evaluation: InterviewEvaluation; webcam: WebcamStats | null | undefined }) {
  const data = evaluation.evaluation_data;
  const hasDetailedRubric = data.rubric_version === "a9-v1" || data.rubric_version === "a9-v2";
  const answerEvaluations = hasDetailedRubric ? data.answer_evaluations ?? [] : [];
  const speech = data.speech_analysis;

  return <div className="mt-6 space-y-7">
    <div className="flex flex-wrap items-end justify-between gap-4 rounded-2xl bg-teal-50 p-5">
      <div>
        <p className="text-xs font-semibold uppercase tracking-wide text-teal-800">Overall practice score</p>
        <p className="mt-1 text-4xl font-semibold text-teal-900">{evaluation.overall_score ?? "—"}<span className="ml-2 text-base font-medium text-teal-800">/ 100</span></p>
      </div>
      <div className="text-sm text-slate-600">
        <p>Candidate: <span className="font-medium text-slate-800">{data.candidate?.name ?? "Not available"}</span></p>
        <p className="mt-1">Target role: <span className="font-medium text-slate-800">{data.interview?.target_role ?? "Not specified"}</span></p>
        <p className="mt-1">Interview date: <span className="font-medium text-slate-800">{data.interview?.interview_date ? formatDate(data.interview.interview_date) : "Not available"}</span></p>
        <p className="mt-1">Questions evaluated: <span className="font-medium text-slate-800">{data.interview?.evaluated_question_count ?? answerEvaluations.length} / {data.interview?.question_count ?? "—"}</span></p>
      </div>
    </div>

    {data.interview_summary && <div><h3 className="text-sm font-semibold text-slate-800">Interview summary</h3><p className="mt-2 text-sm leading-6 text-slate-600">{data.interview_summary}</p></div>}

    {!!data.category_scores?.length && <div>
      <h3 className="text-sm font-semibold text-slate-800">Performance by category</h3>
      <div className="mt-3 grid gap-3 sm:grid-cols-2">
        {data.category_scores.map((category) => <div key={category.category} className="rounded-xl border border-slate-200 p-4">
          <div className="flex items-center justify-between gap-3"><p className="font-medium capitalize text-slate-800">{category.category.replaceAll("_", " ")}</p><p className="font-semibold text-teal-800">{category.score}/100</p></div>
          <p className="mt-1 text-xs text-slate-500">{category.question_count ?? category.answer_count ?? 0} evaluated question{(category.question_count ?? category.answer_count) === 1 ? "" : "s"}</p>
          <ScoreBreakdown scores={category.criterion_scores} />
        </div>)}
      </div>
    </div>}

    <div className="grid gap-5 sm:grid-cols-2">
      <InsightList title="Strengths" items={evaluation.strengths} />
      <InsightList title="Areas to improve" items={evaluation.improvement_areas} />
    </div>

    {!!data.recommendations?.length && <div>
      <h3 className="text-sm font-semibold text-slate-800">Actionable learning recommendations</h3>
      <ul className="mt-2 space-y-2">{data.recommendations.map((item, index) => <li key={`${item.text}-${index}`} className="rounded-xl bg-amber-50 p-3 text-sm leading-6 text-slate-700">{item.text}</li>)}</ul>
    </div>}

    <div>
      <h3 className="text-sm font-semibold text-slate-800">Question-by-question feedback</h3>
      {answerEvaluations.length ? <div className="mt-3 space-y-3">{answerEvaluations.map((item) => <article key={item.question_id} className="rounded-xl border border-slate-200 p-4">
        <div className="flex flex-wrap items-start justify-between gap-3"><div><p className="text-xs font-semibold uppercase tracking-wide text-slate-500">{item.category.replaceAll("_", " ")} · {item.answer_stage.replaceAll("_", " ")}</p><h4 className="mt-1 font-medium leading-6 text-slate-900">{item.question_text}</h4></div><p className="shrink-0 text-lg font-semibold text-teal-800">{item.score}/100</p></div>
        <p className="mt-3 text-sm leading-6 text-slate-600">{item.explanation}</p>
        <ScoreBreakdown scores={item.criterion_scores} />
        {!!item.evidence_quotes.length && <div className="mt-4"><p className="text-xs font-semibold uppercase tracking-wide text-slate-500">Evidence from saved answer</p><ul className="mt-2 space-y-1">{item.evidence_quotes.map((quote, index) => <li key={`${item.answer_id}-${index}`} className="border-l-2 border-teal-300 pl-3 text-sm italic leading-6 text-slate-700">“{quote}”</li>)}</ul></div>}
        <div className="mt-4 grid gap-4 sm:grid-cols-2">
          <InsightList title="Answer strengths" items={item.strengths} />
          <InsightList title="Answer improvements" items={item.improvement_areas} />
        </div>
      </article>)}</div> : <p className="mt-2 text-sm text-slate-500">{hasDetailedRubric ? "No answer-level evaluations are stored in this report." : "This saved report predates the detailed answer rubric. Generate an updated report to see criterion scores and transcript evidence."}</p>}
    </div>

    {speech && <div>
      <h3 className="text-sm font-semibold text-slate-800">Speech analysis</h3>
      <div className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <SpeechMetric label="Words in saved transcripts" value={`${speech.word_count.value}`} detail="Measured from saved text" />
        <SpeechMetric label="Words per minute" value={speech.words_per_minute.value === null ? "Unavailable" : `${speech.words_per_minute.value} WPM`} detail={speech.words_per_minute.status === "estimate" ? "Estimate from saved answer durations" : speech.words_per_minute.reason} />
        <SpeechMetric label="Filler words" value={`${speech.filler_words.count}`} detail={`${speech.filler_words.per_100_words} per 100 transcript words`} />
        <SpeechMetric label="Long pauses" value="Unavailable" detail={speech.long_pauses.reason} />
      </div>
      <p className="mt-2 text-xs leading-5 text-slate-500">Filler counts reflect words present in stored transcripts. Speech timing and delivery patterns are not inferred when timing data is missing.</p>
    </div>}

    <WebcamAnalysis webcam={webcam} />

    <p className="border-t border-slate-100 pt-4 text-xs leading-5 text-slate-500">{data.decision_scope ?? "This report is for interview practice feedback and is not a hiring decision."}</p>
  </div>;
}

function WebcamAnalysis({ webcam }: { webcam: WebcamStats | null | undefined }) {
  const heading = <h3 className="flex items-center gap-2 text-sm font-semibold text-slate-800"><Camera size={16} />Webcam analysis</h3>;
  if (webcam === undefined) return <div>{heading}<p className="mt-2 text-sm text-slate-500">Webcam results could not be loaded.</p></div>;
  if (webcam === null || webcam.monitoring_duration_seconds <= 0) {
    return <div>{heading}<p className="mt-2 text-sm text-slate-500">Webcam monitoring was not used in this interview.</p></div>;
  }
  const summary = summarizeWebcam(webcam);
  return <div>
    {heading}
    <div className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
      <SpeechMetric label="Monitoring duration" value={formatDuration(summary.monitoringSeconds)} detail="Time the webcam was analysed" />
      <SpeechMetric label="Face visible" value={summary.faceVisiblePercent === null ? "Unavailable" : `${summary.faceVisiblePercent}%`} detail={`${formatDuration(summary.faceSeconds)} with a face, ${formatDuration(summary.noFaceSeconds)} without`} />
      <SpeechMetric label="Multiple-face events" value={`${summary.multipleFaceEvents}`} detail={summary.multipleFaceOffsets.length ? `At ${summary.multipleFaceOffsets.map(formatDuration).join(", ")} into monitoring` : "No other person observed"} />
      <SpeechMetric label="Mostly facing" value={summary.directions[0] ? summary.directions[0].direction.replace(/^./, (letter) => letter.toUpperCase()) : "Unavailable"} detail={summary.directions.length ? summary.directions.map((item) => `${item.direction} ${item.percent}%`).join(" · ") : "No head direction measured"} />
    </div>
    <p className="mt-2 text-xs leading-5 text-slate-500">Approximate, sampled observations of face presence and head direction. No images were stored, and these figures are not part of the practice score.</p>
  </div>;
}

function ScoreBreakdown({ scores }: { scores: Record<string, number> }) {
  return <div className="mt-3 grid gap-x-4 gap-y-2 sm:grid-cols-2">
    {(Object.entries(CRITERION_LABELS) as Array<[keyof typeof CRITERION_LABELS, string]>).map(([key, label]) => <div key={key}>
      <div className="mb-1 flex justify-between gap-2 text-xs text-slate-500"><span>{label}</span><span>{scores[key] ?? "—"}</span></div>
      <div className="h-1.5 overflow-hidden rounded-full bg-slate-100"><div className="h-full rounded-full bg-teal-600" style={{ width: `${Math.max(0, Math.min(100, scores[key] ?? 0))}%` }} /></div>
    </div>)}
  </div>;
}

function InsightList({ title, items }: { title: string; items: string[] }) {
  return <div>
    <h3 className="text-sm font-semibold text-slate-800">{title}</h3>
    {items.length ? <ul className="mt-2 list-disc space-y-1 pl-5 text-sm leading-6 text-slate-600">{items.map((item, index) => <li key={`${title}-${index}`}>{item}</li>)}</ul> : <p className="mt-2 text-sm text-slate-500">No items reported.</p>}
  </div>;
}

function SpeechMetric({ label, value, detail }: { label: string; value: string; detail: string }) {
  return <div className="rounded-xl bg-slate-50 p-3"><p className="text-xs font-semibold uppercase tracking-wide text-slate-500">{label}</p><p className="mt-1 font-semibold text-slate-800">{value}</p><p className="mt-1 text-xs leading-5 text-slate-500">{detail}</p></div>;
}

function Info({ label, value, icon }: { label: string; value: string; icon: React.ReactNode }) {
  return <div className="flex items-start gap-2.5"><span className="mt-0.5 text-slate-400">{icon}</span><div><p className="text-xs font-semibold uppercase tracking-wide text-slate-400">{label}</p><p className="mt-1 text-sm font-medium capitalize text-slate-800">{value}</p></div></div>;
}
