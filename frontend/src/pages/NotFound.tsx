import { Link } from "react-router-dom";

export default function NotFound() {
  return <div className="mx-auto max-w-lg py-24 text-center"><p className="text-xs font-bold uppercase tracking-[0.18em] text-teal-700">404 · Page not found</p><h1 className="mt-3 text-3xl font-semibold text-slate-900">This page isn’t here</h1><p className="mt-2 text-sm text-slate-500">The link may be out of date, or the page may have moved.</p><Link to="/dashboard" className="mt-6 inline-flex rounded-xl bg-teal-700 px-4 py-2.5 text-sm font-semibold text-white hover:bg-teal-800">Return to overview</Link></div>;
}
