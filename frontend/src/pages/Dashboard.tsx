import { useEffect, useMemo, useState } from "react";
import { ArrowRight, CalendarDays, CircleCheck, Clock3, FileQuestion, Plus, Sparkles } from "lucide-react";
import { Link } from "react-router-dom";
import { listInterviews } from "../api/interviews";
import { Alert, Button, LoadingState, PageHeading, StatusBadge } from "../components/common/ui";
import { useAuth } from "../context/AuthContext";
import type { Interview } from "../types/api";
import { formatDate, getErrorMessage } from "../utils/errors";

export default function Dashboard() {
  const { user } = useAuth();
  const [interviews, setInterviews] = useState<Interview[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    listInterviews().then(setInterviews).catch((reason) => setError(getErrorMessage(reason))).finally(() => setLoading(false));
  }, []);

  const counts = useMemo(() => ({
    total: interviews.length,
    active: interviews.filter((item) => item.status === "created" || item.status === "in_progress").length,
    completed: interviews.filter((item) => item.status === "completed").length,
  }), [interviews]);

  return <>
    <PageHeading eyebrow="Your workspace" title={`Good ${greeting()}, ${user?.name?.split(" ")[0] ?? "there"}.`} description="A clearer picture of your practice, built from your real preparation history." action={<Link to="/interviews/new"><Button><Plus size={17} />New interview</Button></Link>} />
    {error && <div className="mb-6"><Alert>{error}</Alert></div>}
    <section className="mb-8 grid gap-4 sm:grid-cols-3" aria-label="Interview overview">
      <Metric icon={<FileQuestion size={18} />} label="Total interviews" value={loading ? "—" : counts.total} tint="teal" />
      <Metric icon={<Clock3 size={18} />} label="In preparation" value={loading ? "—" : counts.active} tint="amber" />
      <Metric icon={<CircleCheck size={18} />} label="Completed" value={loading ? "—" : counts.completed} tint="green" />
    </section>
    <section className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm shadow-slate-900/[0.02]">
      <div className="flex flex-col gap-2 border-b border-slate-100 px-5 py-5 sm:flex-row sm:items-center sm:justify-between sm:px-7"><div><h2 className="font-semibold text-slate-900">Interview history</h2><p className="mt-1 text-xs text-slate-500">Your latest preparation sessions</p></div><Link to="/interviews/new" className="inline-flex items-center gap-1 text-sm font-semibold text-teal-800 hover:text-teal-950">Start new <ArrowRight size={15} /></Link></div>
      {loading ? <LoadingState label="Loading your interviews…" /> : error ? <div className="px-6 py-12 text-center text-sm text-slate-500">Your interview history could not be loaded. Retry by refreshing this page.</div> : interviews.length === 0 ? <div className="px-6 py-16 text-center sm:py-20"><div className="mx-auto grid h-14 w-14 place-items-center rounded-2xl bg-teal-50 text-teal-800"><Sparkles size={24} /></div><h3 className="mt-5 text-lg font-semibold text-slate-900">Your preparation starts here</h3><p className="mx-auto mt-2 max-w-md text-sm leading-6 text-slate-500">Upload a resume and add a job description to create your first grounded interview question set.</p><Link to="/interviews/new" className="mt-6 inline-block"><Button><Plus size={16} />Prepare an interview</Button></Link></div> : <div className="divide-y divide-slate-100">{interviews.map((interview) => <Link key={interview.id} to={`/interviews/${interview.id}`} className="group flex flex-col gap-4 px-5 py-5 transition hover:bg-slate-50/70 sm:flex-row sm:items-center sm:justify-between sm:px-7"><div className="flex min-w-0 items-start gap-4"><div className="mt-0.5 hidden h-10 w-10 shrink-0 place-items-center rounded-xl bg-slate-100 text-slate-600 sm:grid"><FileQuestion size={18} /></div><div className="min-w-0"><h3 className="truncate font-semibold text-slate-900 group-hover:text-teal-800">{interview.target_role || "Role not identified"}</h3><p className="mt-1 line-clamp-1 text-sm text-slate-500">{interview.job_description}</p><p className="mt-2 flex items-center gap-1.5 text-xs text-slate-400"><CalendarDays size={13} />{formatDate(interview.created_at)}</p></div></div><div className="flex items-center justify-between gap-4 sm:justify-end"><StatusBadge status={interview.status} /><ArrowRight size={17} className="text-slate-300 transition group-hover:translate-x-0.5 group-hover:text-teal-700" /></div></Link>)}</div>}
    </section>
    <p className="mt-5 text-center text-xs text-slate-400">Start voice practice from an interview with saved questions.</p>
  </>;
}

function Metric({ icon, label, value, tint }: { icon: React.ReactNode; label: string; value: number | string; tint: string }) {
  const colors: Record<string, string> = { teal: "bg-teal-50 text-teal-800", amber: "bg-amber-50 text-amber-700", green: "bg-emerald-50 text-emerald-700" };
  return <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-sm shadow-slate-900/[0.02]"><div className="flex items-center justify-between"><span className="text-sm font-medium text-slate-500">{label}</span><span className={`grid h-9 w-9 place-items-center rounded-xl ${colors[tint]}`}>{icon}</span></div><p className="mt-3 text-3xl font-semibold tracking-tight text-slate-900">{value}</p></div>;
}

function greeting() {
  const hour = new Date().getHours();
  return hour < 12 ? "morning" : hour < 18 ? "afternoon" : "evening";
}
