import { useEffect, useMemo, useState } from "react";
import { ArrowLeft, ArrowRight, BookOpenCheck, BriefcaseBusiness, RefreshCw, Sparkles } from "lucide-react";
import { Link, useLocation, useParams } from "react-router-dom";
import { generateQuestions, getInterview, getInterviewPreparation, getInterviewQuestions } from "../api/interviews";
import { Alert, Button, LoadingState, PageHeading, StatusBadge } from "../components/common/ui";
import { QuestionCard } from "../components/interview/QuestionCard";
import { useInterviewDrafts } from "../context/InterviewDraftContext";
import { getErrorMessage } from "../utils/errors";

export default function InterviewPreparation() {
  const { interviewId = "" } = useParams();
  const location = useLocation();
  const { drafts, saveDraft } = useInterviewDrafts();
  const draft = drafts[interviewId];
  const [interview, setInterview] = useState<Awaited<ReturnType<typeof getInterview>> | null>(null);
  const [persistedQuestions, setPersistedQuestions] = useState<Awaited<ReturnType<typeof getInterviewQuestions>>["questions"]>([]);
  const [reloadedPreparation, setReloadedPreparation] = useState<Awaited<ReturnType<typeof getInterviewPreparation>> | null>(null);
  const [preparationError, setPreparationError] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [retrying, setRetrying] = useState(false);
  const routeError = (location.state as { questionError?: string } | null)?.questionError;
  const questions = useMemo(() => draft?.questions.length ? draft.questions : persistedQuestions, [draft, persistedQuestions]);

  useEffect(() => {
    let active = true;
    const load = async () => {
      try {
        const [item, list] = await Promise.all([getInterview(interviewId), getInterviewQuestions(interviewId)]);
        if (!active) return;
        setInterview(item);
        setPersistedQuestions(list.questions);
        if (item.document_id) {
          try {
            const preparation = await getInterviewPreparation(interviewId);
            if (active) setReloadedPreparation(preparation);
          } catch (reason) {
            if (active) setPreparationError(getErrorMessage(reason, "The saved resume profile could not be reloaded."));
          }
        }
      } catch (reason) {
        if (active) setError(getErrorMessage(reason));
      } finally {
        if (active) setLoading(false);
      }
    };
    void load();
    return () => { active = false; };
  }, [interviewId]);

  const retryGeneration = async () => {
    const preparation = draft?.preparation ?? reloadedPreparation;
    const resume = draft?.resume ?? preparation?.resume;
    const jobDescriptionText = draft?.jobDescriptionText ?? preparation?.job_description.raw_text;
    if (!preparation || !resume || !jobDescriptionText) return;
    setRetrying(true);
    setError("");
    try {
      const generated = await generateQuestions({ resume, job_description: jobDescriptionText, interview_id: interviewId });
      saveDraft({
        interviewId,
        resume,
        jobDescriptionText,
        preparation: { ...preparation, candidate_profile: generated.candidate_profile },
        questions: generated.questions,
      });
      setPersistedQuestions([]);
    } catch (reason) { setError(getErrorMessage(reason, "Question generation could not be completed.")); }
    finally { setRetrying(false); }
  };

  if (loading) return <LoadingState label="Loading your preparation…" />;
  if (error && !interview) return <div className="space-y-5"><Link to="/dashboard" className="inline-flex items-center gap-2 text-sm text-slate-500"><ArrowLeft size={16} />Overview</Link><Alert>{error}</Alert></div>;
  if (!interview) return null;

  const preparation = draft?.preparation ?? reloadedPreparation;
  const profile = preparation?.candidate_profile;
  const parsedJd = preparation?.job_description;
  const retryAvailable = Boolean(
    preparation && (draft?.resume ?? preparation.resume) &&
    (draft?.jobDescriptionText ?? preparation.job_description.raw_text),
  );
  const jdSkills = parsedJd ? [...parsedJd.required_skills, ...parsedJd.preferred_skills] : [];

  return <>
    <Link to="/dashboard" className="mb-5 inline-flex items-center gap-2 text-sm font-medium text-slate-500 hover:text-slate-900"><ArrowLeft size={16} />Back to overview</Link>
    <PageHeading eyebrow="Preparation plan" title={interview.target_role || parsedJd?.job_title || "Interview preparation"} description="Review the profile context and question set before you begin." action={<StatusBadge status={interview.status} />} />
    {routeError && questions.length === 0 && <div className="mb-6"><Alert>{routeError}</Alert></div>}
    {error && <div className="mb-6"><Alert>{error}</Alert></div>}
    <div className="grid gap-5 xl:grid-cols-[minmax(0,1fr)_300px]">
      <div className="space-y-7">
        <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm sm:p-7"><div className="flex items-center gap-3"><span className="grid h-10 w-10 place-items-center rounded-xl bg-teal-50 text-teal-800"><BriefcaseBusiness size={19} /></span><div><h2 className="font-semibold text-slate-900">Candidate and role context</h2><p className="text-xs text-slate-500">Based on resume and JD extraction</p></div></div>
          {profile ? <div className="mt-6 grid gap-6 sm:grid-cols-2"><div><p className="text-xs font-semibold uppercase tracking-wide text-slate-400">Candidate</p><p className="mt-1 text-sm font-semibold text-slate-800">{profile.candidate_name || "Name not found in resume"}</p></div><div><p className="text-xs font-semibold uppercase tracking-wide text-slate-400">Resume document</p><p className="mt-1 truncate text-sm font-semibold text-slate-800">{preparation?.resume.source_document}</p></div><ProfileList title="Skills found" items={profile.skills} /><ProfileList title="Projects" items={profile.projects} /><ProfileList title="Education" items={profile.education} /><ProfileList title="Experience" items={profile.experience} /></div> : <div className="mt-5"><Alert tone="info">{preparationError || "Resume profile data is not available for this interview."}</Alert><p className="mt-4 text-sm text-slate-600">Role: <span className="font-semibold text-slate-900">{interview.target_role || parsedJd?.job_title || "Not identified"}</span></p></div>}
        </section>
        {parsedJd && <section className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm sm:p-7"><h2 className="font-semibold text-slate-900">Job description signals</h2><p className="mt-1 text-xs text-slate-500">Requirements identified in the posting</p>{jdSkills.length ? <div className="mt-4 flex flex-wrap gap-2">{jdSkills.map((skill, index) => <span key={`${skill}-${index}`} className="rounded-full bg-slate-100 px-3 py-1.5 text-xs font-medium text-slate-700">{skill}</span>)}</div> : <p className="mt-4 text-sm text-slate-500">No explicit skill requirements were identified.</p>}<p className="mt-5 line-clamp-5 whitespace-pre-wrap text-sm leading-6 text-slate-600">{parsedJd.raw_text}</p></section>}
        <section><div className="mb-4 flex flex-wrap items-end justify-between gap-3"><div><h2 className="text-xl font-semibold text-slate-900">Your questions</h2><p className="mt-1 text-sm text-slate-500">Each question keeps its source evidence attached.</p></div>{questions.length === 0 && retryAvailable && <Button variant="secondary" onClick={retryGeneration} busy={retrying}><RefreshCw size={15} />Retry generation</Button>}</div>
          {questions.length > 0 ? <div className="space-y-4">{questions.map((question, index) => <QuestionCard key={"question_id" in question ? question.question_id : question.id} question={question} index={index} />)}</div> : <div className="rounded-2xl border border-dashed border-slate-300 bg-white px-6 py-12 text-center"><Sparkles className="mx-auto text-teal-700" size={22} /><p className="mt-3 font-semibold text-slate-800">No questions are available yet</p><p className="mx-auto mt-1 max-w-md text-sm leading-6 text-slate-500">{retryAvailable ? "Review the loaded resume and JD context, then try generation again." : "This interview has no saved questions or reloadable resume context."}</p></div>}
        </section>
      </div>
      <aside className="space-y-4"><div className="rounded-2xl bg-[#102b32] p-6 text-white"><div className="grid h-10 w-10 place-items-center rounded-xl bg-teal-400/15 text-teal-200"><BookOpenCheck size={19} /></div><p className="mt-5 text-xs font-bold uppercase tracking-[0.16em] text-teal-200">Ready to practice?</p><h2 className="mt-2 text-xl font-semibold">Review your story, then take the next step.</h2><p className="mt-3 text-sm leading-6 text-teal-50/65">Start a Pipecat voice session to work through your saved questions with the interviewer.</p><Link to={`/interviews/${interviewId}/live`} className="mt-5 block"><Button className="w-full bg-teal-400 text-[#102b32] hover:bg-teal-300">Start interview <ArrowRight size={16} /></Button></Link></div><Link to={`/interviews/${interviewId}`} className="flex items-center justify-between rounded-2xl border border-slate-200 bg-white p-4 text-sm font-semibold text-slate-700 hover:border-teal-200 hover:text-teal-800">View session details <ArrowRight size={16} /></Link><div className="rounded-2xl border border-slate-200 bg-white p-5"><p className="text-xs font-semibold uppercase tracking-wide text-slate-400">Preparation summary</p><p className="mt-2 text-sm leading-6 text-slate-600">{preparation?.ingestion_summary ?? "Profile summary is not available for this interview."}</p></div></aside>
    </div>
  </>;
}

function ProfileList({ title, items }: { title: string; items: string[] }) {
  return <div><p className="text-xs font-semibold uppercase tracking-wide text-slate-400">{title}</p>{items.length ? <ul className="mt-2 space-y-1.5">{items.slice(0, 6).map((item, index) => <li key={`${title}-${index}`} className="text-sm leading-5 text-slate-700">{item}</li>)}</ul> : <p className="mt-2 text-sm text-slate-400">Not identified</p>}</div>;
}
