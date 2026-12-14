import { useState } from "react";
import { zodResolver } from "@hookform/resolvers/zod";
import { ArrowLeft, ArrowRight, Check, FileText, FileUp, ShieldCheck } from "lucide-react";
import { useForm } from "react-hook-form";
import { Link, useNavigate } from "react-router-dom";
import { z } from "zod";
import { uploadResume } from "../api/documents";
import { generateQuestions, prepareInterview } from "../api/interviews";
import { Alert, Button, FieldError, PageHeading } from "../components/common/ui";
import { useInterviewDrafts } from "../context/InterviewDraftContext";
import type { InterviewDraft } from "../context/InterviewDraftContext";
import { getErrorMessage } from "../utils/errors";

const schema = z.object({ jobDescription: z.string().trim().min(1, "Paste the job description").max(50_000, "Job description must be 50,000 characters or fewer") });
type FormValues = z.infer<typeof schema>;
const MAX_FILE_BYTES = 10 * 1024 * 1024;

export default function NewInterview() {
  const navigate = useNavigate();
  const { saveDraft } = useInterviewDrafts();
  const [file, setFile] = useState<File | null>(null);
  const [fileError, setFileError] = useState("");
  const [error, setError] = useState("");
  const [step, setStep] = useState<"form" | "upload" | "prepare" | "generate">("form");
  const { register, handleSubmit, formState: { errors, isSubmitting } } = useForm<FormValues>({ resolver: zodResolver(schema) });

  const selectFile = (selected: File | undefined) => {
    setFileError("");
    if (!selected) { setFile(null); return; }
    if (!/\.(pdf|txt)$/i.test(selected.name)) { setFile(null); setFileError("Choose a PDF or TXT file."); return; }
    if (selected.size === 0) { setFile(null); setFileError("This file is empty. Choose a resume with readable content."); return; }
    if (selected.size > MAX_FILE_BYTES) { setFile(null); setFileError("Resume files must be 10 MB or smaller."); return; }
    setFile(selected);
  };

  const onSubmit = handleSubmit(async ({ jobDescription }) => {
    setError("");
    if (!file) { setFileError("Choose a PDF or TXT resume to continue."); return; }
    let draft: InterviewDraft | null = null;
    try {
      setStep("upload");
      const uploaded = await uploadResume(file);
      setStep("prepare");
      const preparation = await prepareInterview({ resume: uploaded.resume, job_description: jobDescription, document_id: uploaded.document_id });
      if (!preparation.interview_id) throw new Error("The API prepared your profile but did not return an interview ID.");
      draft = { interviewId: preparation.interview_id, resume: uploaded.resume, jobDescriptionText: jobDescription, preparation, questions: [] };
      saveDraft(draft);
      setStep("generate");
      const generated = await generateQuestions({ resume: uploaded.resume, job_description: jobDescription, interview_id: preparation.interview_id });
      draft = { ...draft, questions: generated.questions, preparation: { ...preparation, candidate_profile: generated.candidate_profile } };
      saveDraft(draft);
      navigate(`/interviews/${preparation.interview_id}/prepare`);
    } catch (reason) {
      if (draft) {
        saveDraft(draft);
        navigate(`/interviews/${draft.interviewId}/prepare`, { state: { questionError: getErrorMessage(reason, "The interview was created, but question generation failed.") } });
      } else {
        setStep("form");
        setError(getErrorMessage(reason, "Interview preparation could not be completed."));
      }
    }
  });

  const busy = isSubmitting || step !== "form";
  const progress: Record<typeof step, { title: string; detail: string }> = {
    form: { title: "Ready when you are", detail: "Your resume and job description stay tied to your account." },
    upload: { title: "Reading your resume", detail: "Checking the file and extracting its text." },
    prepare: { title: "Preparing your profile", detail: "Finding the role and organizing the resume and job description." },
    generate: { title: "Building your question set", detail: "Groq is creating questions from the source evidence." },
  };

  return <>
    <Link to="/dashboard" className="mb-5 inline-flex items-center gap-2 text-sm font-medium text-slate-500 hover:text-slate-900"><ArrowLeft size={16} />Back to overview</Link>
    <PageHeading eyebrow="New preparation" title="Build your interview plan" description="Add a resume and the job description. We’ll use both to prepare a grounded set of questions." />
    <div className="grid gap-6 xl:grid-cols-[minmax(0,1fr)_320px]">
      <form onSubmit={onSubmit} className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm shadow-slate-900/[0.02] sm:p-8" noValidate>
        {error && <div className="mb-6"><Alert>{error}</Alert></div>}
        <div className="mb-7 flex items-center gap-3"><span className="grid h-9 w-9 place-items-center rounded-xl bg-teal-50 text-sm font-bold text-teal-800">01</span><div><h2 className="font-semibold text-slate-900">Resume</h2><p className="text-xs text-slate-500">PDF or TXT · up to 10 MB</p></div></div>
        <label className={`flex min-h-40 cursor-pointer flex-col items-center justify-center rounded-2xl border border-dashed px-5 py-7 text-center transition ${file ? "border-teal-300 bg-teal-50/60" : "border-slate-300 bg-slate-50/50 hover:border-teal-400 hover:bg-teal-50/30"}`}>
          <input type="file" accept=".pdf,.txt,application/pdf,text/plain" className="sr-only" onChange={(event) => selectFile(event.target.files?.[0])} />
          <span className={`grid h-11 w-11 place-items-center rounded-xl ${file ? "bg-teal-100 text-teal-800" : "bg-white text-slate-500 shadow-sm"}`}>{file ? <Check size={20} /> : <FileUp size={20} />}</span>
          {file ? <><span className="mt-3 flex items-center gap-2 text-sm font-semibold text-slate-800"><FileText size={16} className="text-teal-700" />{file.name}</span><span className="mt-1 text-xs text-slate-500">{(file.size / 1024).toFixed(0)} KB · Click to replace</span></> : <><span className="mt-3 text-sm font-semibold text-slate-800">Choose your resume</span><span className="mt-1 text-xs text-slate-500">Click to browse a PDF or TXT file</span></>}
        </label>
        {fileError && <FieldError>{fileError}</FieldError>}

        <div className="mb-4 mt-9 flex items-center gap-3"><span className="grid h-9 w-9 place-items-center rounded-xl bg-teal-50 text-sm font-bold text-teal-800">02</span><div><h2 className="font-semibold text-slate-900">Job description</h2><p className="text-xs text-slate-500">Paste the complete role posting for context.</p></div></div>
        <label className="block"><span className="sr-only">Job description</span><textarea rows={10} {...register("jobDescription")} className="form-input min-h-[220px] resize-y leading-6" placeholder="Paste the job description here, including responsibilities and requirements…" aria-invalid={Boolean(errors.jobDescription)} />{errors.jobDescription && <FieldError>{errors.jobDescription.message}</FieldError>}</label>
        <div className="mt-4 flex items-start gap-2.5 rounded-xl bg-slate-50 p-3.5"><ShieldCheck size={16} className="mt-0.5 shrink-0 text-teal-800" /><p className="text-xs leading-5 text-slate-600">The backend derives the target role from the job description. It does not currently accept a separate role override.</p></div>
        <div className="mt-7 flex flex-col-reverse gap-3 border-t border-slate-100 pt-6 sm:flex-row sm:items-center sm:justify-between"><p className="text-xs text-slate-400">No sample candidate data is used.</p><Button type="submit" busy={busy} disabled={busy}>{busy ? progress[step].title : "Prepare interview"}<ArrowRight size={16} /></Button></div>
      </form>
      <aside className="space-y-4">
        <div className="rounded-2xl bg-[#102b32] p-6 text-white"><div className="flex h-10 w-10 items-center justify-center rounded-xl bg-teal-400/15 text-teal-200"><FileText size={19} /></div><h2 className="mt-4 text-lg font-semibold">Your preparation flow</h2><div className="mt-5 space-y-4">{["Resume extracted", "Profile and role identified", "Grounded questions generated"].map((label, index) => <div key={label} className="flex items-center gap-3"><span className="grid h-6 w-6 place-items-center rounded-full border border-white/15 text-[10px] font-bold text-teal-200">0{index + 1}</span><span className="text-sm text-teal-50/75">{label}</span></div>)}</div></div>
        <div className="rounded-2xl border border-slate-200 bg-white p-5"><p className="text-xs font-bold uppercase tracking-wide text-slate-400">Current step</p><p className="mt-2 text-sm font-semibold text-slate-900">{progress[step].title}</p><p className="mt-1 text-xs leading-5 text-slate-500">{progress[step].detail}</p>{busy && <div className="mt-4 h-1.5 overflow-hidden rounded-full bg-slate-100"><div className="h-full w-2/3 animate-pulse rounded-full bg-teal-600" /></div>}</div>
      </aside>
    </div>
  </>;
}
