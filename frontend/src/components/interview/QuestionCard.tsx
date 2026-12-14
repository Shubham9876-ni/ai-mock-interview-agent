import { BookOpenCheck, Sparkles } from "lucide-react";
import type { GeneratedQuestion, PersistedQuestion } from "../../types/api";

export function QuestionCard({ question, index }: { question: GeneratedQuestion | PersistedQuestion; index: number }) {
  const evidence = "supporting_resume_evidence" in question ? question.supporting_resume_evidence : question.supporting_evidence;
  return <article className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm shadow-slate-900/[0.02] sm:p-6">
    <div className="flex flex-wrap items-center gap-2"><span className="grid h-7 w-7 place-items-center rounded-lg bg-teal-50 text-xs font-bold text-teal-800">{String(index + 1).padStart(2, "0")}</span><span className="rounded-full bg-slate-100 px-2.5 py-1 text-[11px] font-semibold capitalize text-slate-600">{question.category.replaceAll("_", " ")}</span>{question.difficulty && <span className="text-[11px] font-medium capitalize text-slate-400">{question.difficulty}</span>}</div>
    <h3 className="mt-4 text-base font-semibold leading-7 text-slate-900">{question.question_text}</h3>
    {evidence.length > 0 && <div className="mt-4 rounded-xl bg-[#f4f8f6] p-4"><p className="mb-2 flex items-center gap-2 text-[11px] font-bold uppercase tracking-wide text-teal-800"><BookOpenCheck size={14} /> Resume evidence</p><ul className="space-y-1.5">{evidence.map((item, i) => <li key={`${item}-${i}`} className="text-sm leading-6 text-slate-600">“{item}”</li>)}</ul></div>}
    {"related_jd_requirement" in question && question.related_jd_requirement && <p className="mt-3 flex items-start gap-2 text-xs leading-5 text-slate-500"><Sparkles size={14} className="mt-0.5 shrink-0 text-amber-500" /><span>JD requirement: {question.related_jd_requirement}</span></p>}
    {"expected_answer_focus" in question && <p className="mt-4 border-t border-slate-100 pt-3 text-xs leading-5 text-slate-500"><span className="font-semibold text-slate-700">Consider covering:</span> {question.expected_answer_focus}</p>}
  </article>;
}
