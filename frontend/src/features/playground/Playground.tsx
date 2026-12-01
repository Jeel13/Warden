import { useCallback, useEffect, useState } from "react";
import { Bot, Clock, KeyRound, LogOut, ShieldCheck, Sparkles, UserRound } from "lucide-react";
import { demo, DemoError, explain } from "../../api/demo";
import { Button, Card, Mono, Notice, Pill } from "../../components/ui/primitives";
import { Field, Input } from "../../components/ui/forms";
import { Loading } from "../../components/ui/states";
import type { Availability, DemoDelegation, DemoSession } from "../../types/demo";
import { CHAPTERS } from "./copy";
import { Completion, InspectorDrawer, StepCard } from "./StepCard";

type Screen =
  | { kind: "loading" }
  | { kind: "disabled" }
  | { kind: "landing"; notice?: string }
  | { kind: "session"; session: DemoSession }
  | { kind: "ended"; reason: string };

/** The hosted judge demonstration (Specification 10). Exclusive, access-code protected, deterministic. */
export function Playground() {
  const [screen, setScreen] = useState<Screen>({ kind: "loading" });

  const restore = useCallback(async () => {
    try {
      setScreen({ kind: "session", session: await demo.session() });
    } catch (e) {
      if (e instanceof DemoError && e.status === 404) setScreen({ kind: "disabled" });
      else setScreen({ kind: "landing" });
    }
  }, []);

  useEffect(() => {
    document.title = "Warden · Hosted demonstration";
    void restore();
  }, [restore]);

  return (
    <div className="min-h-screen bg-zinc-950">
      <TopBar session={screen.kind === "session" ? screen.session : null}
        onEnded={(reason) => setScreen({ kind: "ended", reason })} />
      <main className="mx-auto max-w-6xl px-4 pb-16 pt-6 sm:px-6">
        {screen.kind === "loading" && <Loading label="Connecting to Warden…" />}
        {screen.kind === "disabled" && (
          <Notice tone="muted">The hosted demonstration is not enabled on this server.</Notice>
        )}
        {screen.kind === "landing" && <Landing notice={screen.notice} onStarted={(session) => setScreen({ kind: "session", session })} />}
        {screen.kind === "session" && (
          <SessionScreen session={screen.session} onSession={(session) => setScreen({ kind: "session", session })}
            onEnded={(reason) => setScreen({ kind: "ended", reason })} />
        )}
        {screen.kind === "ended" && <Ended reason={screen.reason} onRestart={() => setScreen({ kind: "landing" })} />}
      </main>
    </div>
  );
}

// ------------------------------------------------------------------ header and countdown
function useNow(intervalMs = 1000) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    const t = window.setInterval(() => setNow(Date.now()), intervalMs);
    return () => window.clearInterval(t);
  }, [intervalMs]);
  return now;
}

const clock = (seconds: number) => `${Math.floor(seconds / 60)}:${String(Math.max(0, seconds) % 60).padStart(2, "0")}`;

export function deadlines(session: DemoSession, now: number) {
  const absolute = Math.max(0, Math.floor((new Date(session.expires_at).getTime() - now) / 1000));
  const idle = Math.max(0, Math.floor((new Date(session.last_seen_at).getTime() + session.idle_timeout_seconds * 1000 - now) / 1000));
  return { absolute, idle, remaining: Math.min(absolute, idle) };
}

function TopBar({ session, onEnded }: { session: DemoSession | null; onEnded: (reason: string) => void }) {
  const now = useNow();
  const [ending, setEnding] = useState(false);
  const left = session ? deadlines(session, now) : null;
  useEffect(() => {
    if (session && left && left.remaining === 0) onEnded(left.absolute === 0 ? "expired" : "idle");
  }, [session, left, onEnded]);
  async function end() {
    if (!session) return;
    setEnding(true);
    try {
      await demo.end(session.csrf_token);
    } catch {
      /* already ended: the outcome is the same */
    }
    onEnded("ended");
  }
  return (
    <header className="sticky top-0 z-10 border-b border-zinc-800 bg-zinc-950/90 backdrop-blur">
      <div className="mx-auto flex max-w-6xl items-center justify-between gap-3 px-4 py-3 sm:px-6">
        <div className="flex items-center gap-2">
          <ShieldCheck className="h-5 w-5 text-indigo-400" aria-hidden />
          <span className="font-semibold text-zinc-50">Warden</span>
          <span className="hidden text-sm text-zinc-500 sm:inline">Hosted demonstration</span>
        </div>
        {session && left && (
          <div className="flex items-center gap-3">
            <span className={`flex items-center gap-1.5 text-sm tabular-nums ${left.remaining < 120 ? "text-amber-300" : "text-zinc-300"}`}
              title={`Ends at ${new Date(session.expires_at).toLocaleTimeString()} at the latest. Inactive sessions end after ${session.idle_timeout_seconds / 60} minutes.`}
              aria-label="Session time remaining">
              <Clock className="h-4 w-4" aria-hidden /> {clock(left.remaining)} left
            </span>
            <Button onClick={() => void end()} disabled={ending}><LogOut className="h-4 w-4" aria-hidden />{ending ? "Ending…" : "End session"}</Button>
          </div>
        )}
      </div>
    </header>
  );
}

// ------------------------------------------------------------------ landing and access code
function Landing({ notice, onStarted }: { notice?: string; onStarted: (s: DemoSession) => void }) {
  const [availability, setAvailability] = useState<Availability | null>(null);
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<{ message: string; retry: number | null } | null>(null);

  const check = useCallback(() => {
    demo.availability().then(setAvailability, () => setAvailability(null));
  }, []);
  useEffect(() => {
    check();
    const t = window.setInterval(check, 30000);
    return () => window.clearInterval(t);
  }, [check]);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!code.trim()) return;
    setBusy(true);
    setError(null);
    try {
      onStarted(await demo.acquire(code.trim()));
    } catch (failure) {
      setError({ message: explain(failure), retry: failure instanceof DemoError ? failure.retryAfter : null });
      check();
    } finally {
      setBusy(false);
    }
  }

  const inUse = availability && !availability.available;
  return (
    <div className="grid grid-cols-1 gap-8 lg:grid-cols-5">
      <section className="min-w-0 space-y-6 lg:col-span-3">
        <div>
          <Pill tone="info"><Sparkles className="h-3 w-3" aria-hidden /> Live system, fictional data</Pill>
          <h1 className="mt-3 text-3xl font-semibold tracking-tight text-zinc-50 sm:text-4xl">Authorization for AI agents that call business APIs</h1>
          <p className="mt-3 max-w-2xl text-zinc-400">
            Warden sits between AI agents and a SaaS API. Here the API is MerchantHub, a fictional online store. Every agent request is
            authenticated and checked against policy, customer consent, resource ownership and task budgets. Warden then allows it, denies it,
            or holds it for a person to review.
          </p>
        </div>
        <ul className="grid gap-3 sm:grid-cols-3">
          <Feature title="Real decisions" body="Each step goes through the real Warden gateway. You see the decision, reason and execution status Warden recorded." />
          <Feature title="Scripted clients" body="The two agents here are fixed scripts that behave the same every time. They are not LLM-powered." />
          <Feature title="Your own sandbox" body="New fictional customers, orders and credentials for you alone, removed when your 30-minute session ends." />
        </ul>
        <Card title="What you will do (about 10 minutes)">
          <ol className="space-y-2 text-sm text-zinc-300">
            {CHAPTERS.map((c, i) => (
              <li key={c.title} className="flex gap-3">
                <span className="mt-0.5 flex h-5 w-5 flex-none items-center justify-center rounded-full bg-zinc-800 text-xs text-zinc-300">{i + 1}</span>
                <span><span className="font-medium text-zinc-100">{c.title}.</span> <span className="text-zinc-400">{c.intro}</span></span>
              </li>
            ))}
          </ol>
        </Card>
      </section>
      <section className="min-w-0 lg:col-span-2">
        <Card title="Start the demonstration">
          <form onSubmit={(e) => void submit(e)} className="space-y-4">
            {notice && <Notice tone="muted">{notice}</Notice>}
            {availability === null ? null : availability.available ? (
              <Notice tone="good">Available now.</Notice>
            ) : availability.reason === "capacity" ? (
              <Notice tone="warn">
                The demonstration has reached its session limit for now. Please try again in about{" "}
                {Math.max(1, Math.ceil((availability.retry_after_seconds ?? 60) / 60))} minute(s).
              </Notice>
            ) : (
              <Notice tone="warn">
                Another judge is using the demonstration. One person at a time. It should be free again in about{" "}
                {Math.max(1, Math.ceil((availability.retry_after_seconds ?? 60) / 60))} minute(s).
              </Notice>
            )}
            <Field label="Access code" htmlFor="access-code" hint="Provided in the submission's testing instructions.">
              <Input id="access-code" type="password" autoComplete="off" value={code} onChange={(e) => setCode(e.target.value)} maxLength={128} />
            </Field>
            {error && (
              <div role="alert"><Notice tone="bad">
                {error.message}{error.retry ? ` Try again in about ${Math.max(1, Math.ceil(error.retry / 60))} minute(s).` : ""}
              </Notice></div>
            )}
            <Button type="submit" variant="primary" disabled={busy || !code.trim() || !!inUse} className="w-full justify-center">
              <KeyRound className="h-4 w-4" aria-hidden />{busy ? "Preparing your sandbox…" : "Start"}
            </Button>
            <p className="text-xs text-zinc-500">
              Sessions last up to 30 minutes and end after 10 minutes without activity. Ending your session revokes every credential it used.
            </p>
          </form>
        </Card>
      </section>
    </div>
  );
}

function Feature({ title, body }: { title: string; body: string }) {
  return (
    <li className="rounded-lg border border-zinc-800 bg-zinc-900/60 p-3">
      <div className="text-sm font-medium text-zinc-100">{title}</div>
      <p className="mt-1 text-xs leading-relaxed text-zinc-400">{body}</p>
    </li>
  );
}

// ------------------------------------------------------------------ the session
function SessionScreen({ session, onSession, onEnded }: { session: DemoSession; onSession: (s: DemoSession) => void; onEnded: (r: string) => void }) {
  const [running, setRunning] = useState<string | null>(null);
  const [problem, setProblem] = useState<{ step: string; message: string; reload: boolean } | null>(null);
  const [waiting, setWaiting] = useState(false);
  const [inspect, setInspect] = useState<string | null>(null);
  const [delegation, setDelegation] = useState<DemoDelegation | null>(null);

  const refresh = useCallback(async () => {
    try {
      onSession(await demo.session());
    } catch (e) {
      if (e instanceof DemoError && e.status === 401) onEnded("ended");
      else throw e;
    }
  }, [onSession, onEnded]);

  useEffect(() => {
    if (!session.delegation_id) return;
    demo.delegation().then((r) => setDelegation(r.delegation), () => undefined);
  }, [session]);

  async function act(step: string, work: () => Promise<{ state: string }>) {
    setRunning(step);
    setProblem(null);
    setWaiting(false);
    try {
      const result = await work();
      if (result.state === "waiting_for_customer") setWaiting(true);
      await refresh();
    } catch (e) {
      if (e instanceof DemoError && e.code === "demo_session_ended") {
        onEnded("ended");
        return;
      }
      const dropped = e instanceof DemoError && e.status === 0;
      setProblem({
        step,
        reload: dropped,
        message: dropped
          ? "The connection dropped before Warden's answer arrived. Warden may have finished this step; reload to see its recorded result. Nothing is retried automatically."
          : explain(e),
      });
    } finally {
      setRunning(null);
    }
  }

  const run = (step: string) => act(step, () => demo.step(step, session.csrf_token));
  const decide = (step: string, approvalId: string, verb: "approve" | "reject") =>
    act(step, () => demo.decide(approvalId, verb, session.csrf_token));
  const done = session.steps.filter((s) => s.state === "done").length;

  return (
    <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
      <div className="min-w-0 space-y-8 lg:col-span-2">
        <div>
          <h1 className="text-2xl font-semibold text-zinc-50">Your demonstration</h1>
          <p className="mt-1 text-sm text-zinc-400">
            Run each step in order. Each result is Warden's recorded answer: the authorization decision, and separately what was executed.
            Use <span className="text-zinc-200">Inspect</span> to see every check Warden ran.
          </p>
          <div className="mt-3 h-1.5 overflow-hidden rounded-full bg-zinc-800" role="progressbar" aria-valuemin={0}
            aria-valuemax={session.steps.length} aria-valuenow={done} aria-label="Steps completed">
            <div className="h-full bg-indigo-500 transition-all" style={{ width: `${(done / session.steps.length) * 100}%` }} />
          </div>
          <p className="mt-1 text-xs text-zinc-500">{done} of {session.steps.length} steps complete</p>
        </div>
        {session.completed && <Completion session={session} onInspect={setInspect} />}
        {CHAPTERS.map((chapter, ci) => (
          <section key={chapter.title} aria-labelledby={`chapter-${ci}`}>
            <h2 id={`chapter-${ci}`} className="text-sm font-semibold uppercase tracking-wide text-zinc-400">{ci + 1}. {chapter.title}</h2>
            <p className="mb-3 text-sm text-zinc-500">{chapter.intro}</p>
            <div className="space-y-3">
              {chapter.steps.map((id) => {
                const step = session.steps.find((s) => s.id === id)!;
                return (
                  <StepCard key={id} number={session.steps.indexOf(step) + 1} step={step} session={session}
                    running={running === id} anyRunning={running !== null} waiting={waiting && id === "complete_delegation"}
                    problem={problem?.step === id ? problem : null} onRun={() => void run(id)}
                    onDecide={(approvalId, verb) => void decide(id, approvalId, verb)} onInspect={setInspect}
                    onReload={() => void refresh().catch(() => setProblem({ step: id, reload: true, message: explain(new DemoError(0, "network_error", null, null)) }))} />
                );
              })}
            </div>
          </section>
        ))}
      </div>
      <aside className="min-w-0 space-y-4 lg:sticky lg:top-20 lg:self-start">
        <CustomerCard session={session} />
        <AgentsCard session={session} />
        <DelegationCard delegation={delegation} />
      </aside>
      <InspectorDrawer requestId={inspect} onClose={() => setInspect(null)} />
    </div>
  );
}

function CustomerCard({ session }: { session: DemoSession }) {
  const [shown, setShown] = useState(false);
  const [copied, setCopied] = useState(false);
  const password = session.customer.password;
  async function copy() {
    if (!password) return;
    try {
      await navigator.clipboard.writeText(password);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      setShown(true);
    }
  }
  return (
    <Card title={<span className="flex items-center gap-2"><UserRound className="h-4 w-4 text-zinc-400" aria-hidden />Your fictional customer</span>}>
      <dl className="space-y-2 text-sm">
        <div><dt className="text-xs text-zinc-500">Customer ID</dt><dd><Mono className="text-sm" data-testid="customer-id">{session.customer.username ?? "—"}</Mono></dd></div>
        <div>
          <dt className="text-xs text-zinc-500">Password</dt>
          <dd className="flex items-center gap-2">
            {password ? <Mono className="text-sm" data-testid="customer-password">{shown ? password : "•".repeat(password.length)}</Mono> : <span className="text-zinc-500">unavailable</span>}
            {password && <button type="button" className="text-xs text-indigo-300 hover:underline" onClick={() => setShown((v) => !v)}>{shown ? "Hide" : "Show"}</button>}
            {password && <button type="button" className="text-xs text-indigo-300 hover:underline" onClick={() => void copy()}>{copied ? "Copied" : "Copy"}</button>}
          </dd>
        </div>
        {session.fixtures.orders && (
          <div><dt className="text-xs text-zinc-500">Orders</dt>
            <dd className="text-zinc-300">#{session.fixtures.orders.own} is theirs; #{session.fixtures.orders.other} belongs to someone else</dd></div>
        )}
      </dl>
      <p className="mt-3 text-xs text-zinc-500">Created for this session only and disabled when it ends.</p>
    </Card>
  );
}

function AgentsCard({ session }: { session: DemoSession }) {
  return (
    <Card title={<span className="flex items-center gap-2"><Bot className="h-4 w-4 text-zinc-400" aria-hidden />Agents</span>}>
      <ul className="space-y-3 text-sm">
        {(["scout", "assistant"] as const).map((k) => (
          <li key={k}>
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-medium text-zinc-100">{session.agents[k].name}</span>
              <Pill tone="muted">{session.agents[k].agent_type}</Pill>
            </div>
            <div className="text-xs text-zinc-500">{session.agents[k].client}</div>
          </li>
        ))}
      </ul>
      <p className="mt-3 text-xs text-zinc-500">
        These hosted agents are fixed scripts, not LLM agents. Their credentials stay on the server and never reach your browser.
      </p>
    </Card>
  );
}

const dollars = (cents: number | null | undefined) => (cents == null ? "—" : `$${(cents / 100).toFixed(2)}`);

function DelegationCard({ delegation }: { delegation: DemoDelegation | null }) {
  if (!delegation) {
    return (
      <Card title="Delegation and budget">
        <p className="text-sm text-zinc-500">No delegation yet. It appears after the customer consents.</p>
      </Card>
    );
  }
  const b = delegation.budget;
  const total = b.budget_cents ?? 0;
  const pct = (n: number) => (total ? `${Math.min(100, (n / total) * 100)}%` : "0%");
  return (
    <Card title="Delegation and budget" actions={<Pill tone={delegation.status === "active" ? "good" : "bad"}>{delegation.status}</Pill>}>
      <div className="space-y-3 text-sm">
        <div>
          <div className="flex justify-between text-xs text-zinc-400"><span>Spent {dollars(b.consumed_cents)}</span><span>of {dollars(b.budget_cents)}</span></div>
          <div className="mt-1 flex h-2 overflow-hidden rounded-full bg-zinc-800" aria-hidden>
            <div className="bg-emerald-500" style={{ width: pct(b.consumed_cents) }} />
            <div className="bg-amber-400" style={{ width: pct(b.reserved_cents) }} />
          </div>
          {b.reserved_cents > 0 && <p className="mt-1 text-xs text-amber-300">{dollars(b.reserved_cents)} reserved by a pending review</p>}
        </div>
        <div className="text-xs text-zinc-500">Operations: {delegation.operations.join(", ")}</div>
        {delegation.tasks.length > 0 && (
          <div>
            <div className="mb-1 text-xs font-medium text-zinc-400">Tasks</div>
            <ul className="space-y-1">
              {delegation.tasks.map((t, i) => (
                <li key={t.id} className="flex items-center justify-between gap-2 text-xs">
                  <span className="text-zinc-300">Task {i + 1}: {dollars(t.budget.consumed_cents)} of {dollars(t.budget_cents)}</span>
                  <Pill tone={t.status === "active" ? "good" : t.status === "revoked" ? "bad" : "muted"}>{t.status}</Pill>
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </Card>
  );
}

function Ended({ reason, onRestart }: { reason: string; onRestart: () => void }) {
  const text: Record<string, string> = {
    expired: "Your 30-minute session has ended.",
    idle: "Your session ended after 10 minutes without activity.",
    ended: "Your session has ended.",
  };
  return (
    <div className="mx-auto max-w-lg py-12 text-center">
      <ShieldCheck className="mx-auto h-10 w-10 text-indigo-400" aria-hidden />
      <h1 className="mt-4 text-2xl font-semibold text-zinc-50">{text[reason] ?? text.ended}</h1>
      <p className="mt-2 text-sm text-zinc-400">
        Every credential, delegation and task it used has been revoked, pending reviews were rejected, and its fictional customers were
        disabled. The records remain in Warden's audit history.
      </p>
      <div className="mt-6"><Button variant="primary" onClick={onRestart}>Back to the start</Button></div>
    </div>
  );
}
