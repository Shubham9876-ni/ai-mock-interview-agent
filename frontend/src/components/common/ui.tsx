import type { ButtonHTMLAttributes, PropsWithChildren } from "react";
import { LoaderCircle } from "lucide-react";

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "primary" | "secondary" | "ghost" | "danger"; busy?: boolean };

const buttonStyles = {
  primary: "bg-teal-700 text-white hover:bg-teal-800 focus-visible:ring-teal-500",
  secondary: "border border-slate-200 bg-white text-slate-700 hover:bg-slate-50 focus-visible:ring-slate-400",
  ghost: "text-slate-600 hover:bg-slate-100 focus-visible:ring-slate-400",
  danger: "bg-rose-600 text-white hover:bg-rose-700 focus-visible:ring-rose-500",
};

export function Button({ variant = "primary", busy, disabled, children, className = "", ...props }: ButtonProps) {
  return <button className={`inline-flex min-h-11 items-center justify-center gap-2 rounded-xl px-4 py-2.5 text-sm font-semibold transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-offset-2 disabled:cursor-not-allowed disabled:opacity-55 ${buttonStyles[variant]} ${className}`} disabled={disabled || busy} {...props}>
    {busy && <LoaderCircle size={17} className="animate-spin" aria-hidden="true" />}{children}
  </button>;
}

export function Alert({ children, tone = "error" }: PropsWithChildren<{ tone?: "error" | "info" | "success" }>) {
  const styles = { error: "border-rose-200 bg-rose-50 text-rose-800", info: "border-sky-200 bg-sky-50 text-sky-900", success: "border-emerald-200 bg-emerald-50 text-emerald-900" };
  return <div role={tone === "error" ? "alert" : "status"} className={`rounded-xl border px-4 py-3 text-sm leading-6 ${styles[tone]}`}>{children}</div>;
}

export function LoadingState({ label = "Loading" }: { label?: string }) {
  return <div className="flex items-center justify-center gap-3 py-16 text-sm text-slate-500"><LoaderCircle className="animate-spin text-teal-700" size={20} />{label}</div>;
}

export function PageHeading({ eyebrow, title, description, action }: { eyebrow?: string; title: string; description?: string; action?: React.ReactNode }) {
  return <div className="mb-8 flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
    <div>{eyebrow && <p className="mb-2 text-xs font-bold uppercase tracking-[0.18em] text-teal-700">{eyebrow}</p>}<h1 className="text-3xl font-semibold tracking-tight text-slate-900 sm:text-4xl">{title}</h1>{description && <p className="mt-2 max-w-2xl text-sm leading-6 text-slate-500">{description}</p>}</div>{action}
  </div>;
}

export function FieldError({ children }: PropsWithChildren) {
  return <p className="mt-1.5 text-xs font-medium text-rose-700">{children}</p>;
}

export function StatusBadge({ status }: { status: string }) {
  const styles: Record<string, string> = {
    created: "bg-amber-50 text-amber-800 ring-amber-200",
    in_progress: "bg-sky-50 text-sky-800 ring-sky-200",
    completed: "bg-emerald-50 text-emerald-800 ring-emerald-200",
    cancelled: "bg-slate-100 text-slate-600 ring-slate-200",
  };
  return <span className={`inline-flex rounded-full px-2.5 py-1 text-xs font-semibold capitalize ring-1 ring-inset ${styles[status] ?? styles.created}`}>{status.replaceAll("_", " ")}</span>;
}
