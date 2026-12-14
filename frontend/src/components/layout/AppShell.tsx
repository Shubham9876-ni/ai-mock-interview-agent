import { useState } from "react";
import { NavLink, Outlet, useNavigate } from "react-router-dom";
import { ArrowUpRight, BrainCircuit, ChevronDown, CircleUserRound, LayoutDashboard, LogOut, Menu, Plus, X } from "lucide-react";
import { useAuth } from "../../context/AuthContext";
import { useInterviewDrafts } from "../../context/InterviewDraftContext";

const navItems = [
  { to: "/dashboard", label: "Overview", icon: LayoutDashboard },
  { to: "/interviews/new", label: "New interview", icon: Plus },
];

export function AppShell() {
  const { user, signOut } = useAuth();
  const { clearDrafts } = useInterviewDrafts();
  const [mobileOpen, setMobileOpen] = useState(false);
  const [profileOpen, setProfileOpen] = useState(false);
  const navigate = useNavigate();

  const logout = () => {
    signOut();
    clearDrafts();
    navigate("/login", { replace: true });
  };

  const sidebar = <aside className="flex h-full flex-col bg-[#102b32] text-white">
    <div className="flex h-[76px] items-center gap-3 border-b border-white/10 px-6">
      <div className="grid h-10 w-10 place-items-center rounded-xl bg-teal-400 text-[#102b32]"><BrainCircuit size={22} /></div>
      <div><div className="font-semibold tracking-tight">MockMate</div><div className="text-[11px] text-teal-100/65">Interview coach</div></div>
    </div>
    <div className="px-4 pt-7"><p className="px-3 pb-3 text-[10px] font-bold uppercase tracking-[0.18em] text-teal-100/45">Workspace</p>
      <nav className="space-y-1" aria-label="Main navigation">{navItems.map(({ to, label, icon: Icon }) => <NavLink key={to} to={to} onClick={() => setMobileOpen(false)} className={({ isActive }) => `flex items-center gap-3 rounded-xl px-3 py-3 text-sm font-medium transition ${isActive ? "bg-white/12 text-white" : "text-teal-50/65 hover:bg-white/6 hover:text-white"}`}><Icon size={18} />{label}</NavLink>)}</nav>
    </div>
    <div className="mt-auto p-4"><div className="rounded-2xl border border-white/10 bg-white/[0.04] p-4"><div className="mb-3 flex items-center gap-2 text-xs font-semibold text-teal-100"><span className="h-2 w-2 rounded-full bg-emerald-400" />Preparation workspace</div><p className="text-xs leading-5 text-teal-50/55">Build a grounded question set from your resume and a real job description.</p><button onClick={() => { navigate("/interviews/new"); setMobileOpen(false); }} className="mt-3 inline-flex items-center gap-1 text-xs font-semibold text-teal-200 hover:text-white">Prepare an interview <ArrowUpRight size={14} /></button></div><p className="px-2 pt-4 text-[10px] text-teal-100/30">Practice saved questions over voice.</p></div>
  </aside>;

  return <div className="min-h-screen bg-[#f6f8f7]">
    <div className="hidden lg:fixed lg:inset-y-0 lg:block lg:w-[260px]">{sidebar}</div>
    {mobileOpen && <div className="fixed inset-0 z-50 lg:hidden"><button className="absolute inset-0 bg-slate-950/45" aria-label="Close navigation" onClick={() => setMobileOpen(false)} /> <div className="relative h-full w-[280px]">{sidebar}<button aria-label="Close navigation" onClick={() => setMobileOpen(false)} className="absolute right-3 top-5 text-white"><X size={20} /></button></div></div>}
    <div className="lg:pl-[260px]">
      <header className="sticky top-0 z-30 flex h-[76px] items-center justify-between border-b border-slate-200/70 bg-white/90 px-4 backdrop-blur sm:px-8 lg:px-10">
        <button className="rounded-lg p-2 text-slate-600 hover:bg-slate-100 lg:hidden" aria-label="Open navigation" onClick={() => setMobileOpen(true)}><Menu size={20} /></button>
        <div className="hidden text-sm text-slate-500 sm:block">Your practice, thoughtfully prepared.</div>
        <div className="relative ml-auto">
          <button onClick={() => setProfileOpen((open) => !open)} aria-expanded={profileOpen} className="flex items-center gap-3 rounded-xl px-2 py-1.5 text-left hover:bg-slate-50">
            <span className="grid h-9 w-9 place-items-center rounded-full bg-[#d8ece5] text-sm font-bold text-teal-900">{user?.name?.trim().charAt(0).toUpperCase() || <CircleUserRound size={19} />}</span>
            <span className="hidden min-w-0 sm:block"><span className="block max-w-40 truncate text-sm font-semibold text-slate-800">{user?.name}</span><span className="block max-w-40 truncate text-xs text-slate-500">{user?.email}</span></span><ChevronDown size={15} className="text-slate-400" />
          </button>
          {profileOpen && <div className="absolute right-0 mt-2 w-52 rounded-xl border border-slate-200 bg-white p-1.5 shadow-lg"><div className="border-b border-slate-100 px-3 py-2 text-xs text-slate-500">Signed in as <span className="block truncate font-medium text-slate-800">{user?.email}</span></div><button onClick={logout} className="flex w-full items-center gap-2 rounded-lg px-3 py-2.5 text-sm text-slate-700 hover:bg-slate-50"><LogOut size={16} />Log out</button></div>}
        </div>
      </header>
      <main className="mx-auto min-h-[calc(100vh-76px)] max-w-[1440px] px-4 py-8 sm:px-8 lg:px-10 lg:py-10"><Outlet /></main>
    </div>
  </div>;
}
