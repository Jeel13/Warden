import { Activity, Bot, CheckSquare, FileSearch, KeyRound, LayoutDashboard, ListChecks, LogOut, Menu, Network, ScrollText, ShieldCheck, Waypoints, X } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { approvals } from "../../api/admin";
import { useHealth } from "../../hooks/useHealth";
import { useResource } from "../../hooks/useResource";
import { Link, useLocation } from "../../lib/router";
import { useAdmin, useSessionState } from "../../lib/session";

export const NAV = [
  { to: "/", label: "Overview", icon: LayoutDashboard },
  { to: "/requests", label: "Requests", icon: Activity },
  { to: "/approvals", label: "Approvals", icon: CheckSquare },
  { to: "/audit", label: "Audit logs", icon: ScrollText },
  { to: "/agents", label: "Agents", icon: Bot },
  { to: "/services", label: "Services", icon: Network },
  { to: "/policies", label: "Policies", icon: FileSearch },
  { to: "/delegations", label: "Delegations", icon: KeyRound },
  { to: "/task-grants", label: "Task grants", icon: ListChecks },
] as const;

function active(path: string, to: string) {
  return to === "/" ? path === "/" : path === to || path.startsWith(to + "/");
}

function HealthDot({ label, state }: { label: string; state: "checking" | "ok" | "unavailable" }) {
  const color = state === "ok" ? "bg-emerald-400" : state === "checking" ? "bg-zinc-500" : "bg-rose-500";
  return (
    <span className="flex items-center gap-1.5" title={`${label}: ${state}`}>
      <span className={`h-2 w-2 rounded-full ${color}`} aria-hidden />
      <span className="text-zinc-400">{label}</span>
      <span className="sr-only">{state}</span>
    </span>
  );
}

export function AppShell({ children }: { children: ReactNode }) {
  const session = useAdmin();
  const { signOut } = useSessionState();
  const { path } = useLocation();
  const health = useHealth();
  const pending = useResource(() => approvals.pendingCount(), [path], 15000);
  useEffect(() => {
    const refresh = () => pending.reload();
    window.addEventListener("warden:approvals-changed", refresh);
    return () => window.removeEventListener("warden:approvals-changed", refresh);
  }, [pending.reload]); // eslint-disable-line react-hooks/exhaustive-deps
  const [open, setOpen] = useState(false);
  const nav = (
    <nav aria-label="Main" className="flex flex-col gap-0.5 p-2">
      {NAV.map(({ to, label, icon: Icon }) => (
        <Link key={to} to={to} onClick={() => setOpen(false)} aria-current={active(path, to) ? "page" : undefined}
          className={`flex items-center gap-2.5 rounded-md px-2.5 py-1.5 text-sm ${active(path, to) ? "bg-zinc-800 text-zinc-50" : "text-zinc-400 hover:bg-zinc-900 hover:text-zinc-200"}`}>
          <Icon className="h-4 w-4" aria-hidden />
          <span className="flex-1">{label}</span>
          {to === "/approvals" && pending.data ? (
            <span className="rounded-full bg-amber-500/15 px-1.5 text-xs font-medium text-amber-300" aria-label={`${pending.data} pending`}>
              {pending.data >= 100 ? "100+" : pending.data}
            </span>
          ) : null}
        </Link>
      ))}
    </nav>
  );
  return (
    <div className="flex min-h-screen">
      <aside className="sticky top-0 hidden h-screen w-56 shrink-0 flex-col border-r border-zinc-800 bg-zinc-950 md:flex">
        <div className="flex items-center gap-2 px-4 py-4">
          <ShieldCheck className="h-5 w-5 text-indigo-400" aria-hidden />
          <span className="font-semibold tracking-tight text-zinc-50">Warden</span>
          <Waypoints className="ml-auto h-3.5 w-3.5 text-zinc-600" aria-hidden />
        </div>
        {nav}
        <div className="mt-auto border-t border-zinc-800 p-3 text-xs text-zinc-500">Authorization gateway for AI agents. {import.meta.env.PROD ? "Local evaluation build" : "Development build"}; not production ready.</div>
      </aside>
      {open && (
        <div className="fixed inset-0 z-40 bg-black/70 md:hidden" onClick={() => setOpen(false)}>
          <aside className="h-full w-64 border-r border-zinc-800 bg-zinc-950" onClick={(e) => e.stopPropagation()}>
            <div className="flex items-center justify-between px-4 py-4">
              <span className="font-semibold text-zinc-50">Warden</span>
              <button type="button" onClick={() => setOpen(false)} aria-label="Close navigation"><X className="h-4 w-4" /></button>
            </div>
            {nav}
          </aside>
        </div>
      )}
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-30 flex items-center gap-3 border-b border-zinc-800 bg-zinc-950/90 px-4 py-2.5 backdrop-blur">
          <button type="button" className="md:hidden" onClick={() => setOpen(true)} aria-label="Open navigation"><Menu className="h-5 w-5" /></button>
          <div className="flex items-center gap-3 text-xs" aria-label="Backend health">
            <HealthDot label="API" state={health.live} />
            <HealthDot label="Database" state={health.ready} />
          </div>
          <div className="ml-auto flex items-center gap-3 text-sm">
            <span className="hidden text-zinc-400 sm:inline">
              <span className="text-zinc-200">{session.administrator.username}</span> · {session.organization.name}
            </span>
            <button type="button" onClick={() => void signOut()} className="flex items-center gap-1 rounded-md border border-zinc-800 px-2 py-1 text-zinc-300 hover:bg-zinc-900">
              <LogOut className="h-3.5 w-3.5" aria-hidden /> Sign out
            </button>
          </div>
        </header>
        <main className="mx-auto w-full max-w-7xl flex-1 px-4 py-6 md:px-8">{children}</main>
      </div>
    </div>
  );
}
