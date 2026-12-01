import { type ButtonHTMLAttributes, type ReactNode } from "react";
import { Link } from "../../lib/router";

type Variant = "primary" | "secondary" | "danger" | "ghost";
const VARIANTS: Record<Variant, string> = {
  primary: "bg-indigo-500 text-white hover:bg-indigo-400 border-indigo-400/40",
  secondary: "bg-zinc-800 text-zinc-100 hover:bg-zinc-700 border-zinc-700",
  danger: "bg-rose-600/90 text-white hover:bg-rose-500 border-rose-500/40",
  ghost: "bg-transparent text-zinc-300 hover:bg-zinc-800 border-transparent",
};

export function Button({ variant = "secondary", className = "", ...rest }: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant }) {
  return (
    <button
      type="button"
      className={`inline-flex items-center gap-1.5 rounded-md border px-3 py-1.5 text-sm font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-indigo-400 ${VARIANTS[variant]} ${className}`}
      {...rest}
    />
  );
}

export function Card({ title, actions, children, className = "" }: { title?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={`rounded-lg border border-zinc-800 bg-zinc-900/60 ${className}`}>
      {(title || actions) && (
        <header className="flex items-center justify-between gap-2 border-b border-zinc-800 px-4 py-2.5">
          <h2 className="text-sm font-semibold text-zinc-100">{title}</h2>
          <div className="flex items-center gap-2">{actions}</div>
        </header>
      )}
      <div className="p-4">{children}</div>
    </section>
  );
}

export function PageHeader({ title, description, actions, back }: { title: ReactNode; description?: ReactNode; actions?: ReactNode; back?: { to: string; label: string } }) {
  return (
    <div className="mb-6 flex flex-wrap items-end justify-between gap-3">
      <div className="min-w-0">
        {back && (
          <Link to={back.to} className="mb-1 inline-block text-xs text-zinc-400 hover:text-zinc-200">
            ← {back.label}
          </Link>
        )}
        <h1 className="truncate text-xl font-semibold text-zinc-50">{title}</h1>
        {description && <p className="mt-1 max-w-3xl text-sm text-zinc-400">{description}</p>}
      </div>
      {actions && <div className="flex flex-wrap gap-2">{actions}</div>}
    </div>
  );
}

export function Mono({ children, className = "", ...rest }: { children: ReactNode; className?: string; "data-testid"?: string }) {
  return <span className={`font-mono text-[12px] text-zinc-300 ${className}`} {...rest}>{children}</span>;
}

export function KeyValue({ items }: { items: [ReactNode, ReactNode][] }) {
  return (
    <dl className="grid grid-cols-1 gap-x-6 gap-y-2 text-sm sm:grid-cols-[minmax(8rem,auto)_1fr]">
      {items.map(([k, v], i) => (
        <div key={i} className="contents">
          <dt className="text-zinc-500">{k}</dt>
          <dd className="min-w-0 break-words text-zinc-200">{v ?? "—"}</dd>
        </div>
      ))}
    </dl>
  );
}

export function Stat({ label, value, hint, tone = "neutral", to }: { label: string; value: ReactNode; hint?: ReactNode; tone?: Tone; to?: string }) {
  const body = (
    <div className={`h-full rounded-lg border bg-zinc-900/60 px-4 py-3 ${tone === "neutral" ? "border-zinc-800" : TONE_BORDER[tone]}`}>
      <div className="text-xs uppercase tracking-wide text-zinc-500">{label}</div>
      <div className={`mt-1 text-2xl font-semibold tabular-nums ${TONE_TEXT[tone]}`}>{value}</div>
      {hint && <div className="mt-0.5 text-xs text-zinc-500">{hint}</div>}
    </div>
  );
  return to ? <Link to={to} className="block hover:opacity-90">{body}</Link> : body;
}

export type Tone = "neutral" | "good" | "bad" | "warn" | "info" | "muted";
export const TONE_TEXT: Record<Tone, string> = {
  neutral: "text-zinc-100", good: "text-emerald-400", bad: "text-rose-400", warn: "text-amber-400", info: "text-indigo-300", muted: "text-zinc-500",
};
const TONE_BORDER: Record<Tone, string> = {
  neutral: "border-zinc-800", good: "border-emerald-500/30", bad: "border-rose-500/30", warn: "border-amber-500/40", info: "border-indigo-500/30", muted: "border-zinc-800",
};
const PILL: Record<Tone, string> = {
  neutral: "bg-zinc-800 text-zinc-200 ring-zinc-700", good: "bg-emerald-500/10 text-emerald-300 ring-emerald-500/30",
  bad: "bg-rose-500/10 text-rose-300 ring-rose-500/30", warn: "bg-amber-500/10 text-amber-300 ring-amber-500/30",
  info: "bg-indigo-500/10 text-indigo-300 ring-indigo-500/30", muted: "bg-zinc-900 text-zinc-500 ring-zinc-800",
};

export function Pill({ tone = "neutral", children, title }: { tone?: Tone; children: ReactNode; title?: string }) {
  return (
    <span title={title} className={`inline-flex items-center gap-1 whitespace-nowrap rounded-full px-2 py-0.5 text-xs font-medium ring-1 ring-inset ${PILL[tone]}`}>
      {children}
    </span>
  );
}

export function Notice({ tone = "info", children }: { tone?: Tone; children: ReactNode }) {
  const styles: Record<Tone, string> = {
    neutral: "border-zinc-700 bg-zinc-900 text-zinc-300", good: "border-emerald-500/30 bg-emerald-500/5 text-emerald-200",
    bad: "border-rose-500/30 bg-rose-500/5 text-rose-200", warn: "border-amber-500/30 bg-amber-500/5 text-amber-200",
    info: "border-indigo-500/30 bg-indigo-500/5 text-indigo-200", muted: "border-zinc-800 bg-zinc-900 text-zinc-400",
  };
  return <div className={`rounded-md border px-3 py-2 text-sm ${styles[tone]}`}>{children}</div>;
}
