import type { ReactNode } from "react";
import { AppShell } from "./components/layout/AppShell";
import { EmptyState, Loading } from "./components/ui/states";
import { PageHeader } from "./components/ui/primitives";
import { match, useLocation } from "./lib/router";
import { SessionProvider, useSessionState } from "./lib/session";
import { LoginPage } from "./pages/LoginPage";
import { ConsentPage } from "./pages/ConsentPage";
import { CustomerPage } from "./pages/CustomerPage";
import { Playground } from "./features/playground/Playground";
import { Overview } from "./features/overview/Overview";
import { RequestList, RequestInspector } from "./features/requests/Requests";
import { AuditList, AuditDetail } from "./features/audit/Audit";
import { AgentList, AgentDetail } from "./features/agents/Agents";
import { DelegationList, DelegationDetail } from "./features/delegations/Delegations";
import { TaskList, TaskDetail } from "./features/delegations/Tasks";
import { ApprovalList, ApprovalDetail } from "./features/approvals/Approvals";
import { PolicyList, PolicyDetail, PolicyEditor } from "./features/policies/Policies";
import { ServiceList, ServiceDetail } from "./features/services/Services";

type Route = [string, (p: Record<string, string>) => ReactNode];
const ROUTES: Route[] = [
  ["/", () => <Overview />],
  ["/requests", () => <RequestList />],
  ["/requests/:id", (p) => <RequestInspector id={p.id} />],
  ["/audit", () => <AuditList />],
  ["/audit/:id", (p) => <AuditDetail id={p.id} />],
  ["/agents", () => <AgentList />],
  ["/agents/:id", (p) => <AgentDetail id={p.id} />],
  ["/services", () => <ServiceList />],
  ["/services/:id", (p) => <ServiceDetail id={p.id} />],
  ["/policies", () => <PolicyList />],
  ["/policies/new", () => <PolicyEditor />],
  ["/policies/:id", (p) => <PolicyDetail id={p.id} />],
  ["/policies/:id/edit", (p) => <PolicyEditor id={p.id} />],
  ["/delegations", () => <DelegationList />],
  ["/delegations/:id", (p) => <DelegationDetail id={p.id} />],
  ["/task-grants", () => <TaskList />],
  ["/task-grants/:id", (p) => <TaskDetail id={p.id} />],
  ["/approvals", () => <ApprovalList />],
  ["/approvals/:id", (p) => <ApprovalDetail id={p.id} />],
];

function AdminRoutes() {
  const { path } = useLocation();
  for (const [pattern, render] of ROUTES) {
    const params = match(pattern, path);
    if (params) return <>{render(params)}</>;
  }
  return (
    <>
      <PageHeader title="Not found" />
      <EmptyState title="There is no page at this address." />
    </>
  );
}

function Admin() {
  const { state, signIn } = useSessionState();
  if (state.status === "loading") return <Loading label="Checking session…" />;
  if (state.status === "anonymous") return <LoginPage onSignIn={signIn} expired={state.expired} />;
  return (
    <AppShell>
      <AdminRoutes />
    </AppShell>
  );
}

/** Customer pages are separate experiences outside the administrator shell and session. */
export function Root() {
  const { path } = useLocation();
  const consent = match("/consent/:id", path);
  if (consent && /^[0-9a-f-]{36}$/.test(consent.id)) return <ConsentPage consentId={consent.id} />;
  if (path === "/customer") return <CustomerPage />;
  if (path === "/playground") return <Playground />; // the hosted demonstration: visitor session only, never the admin shell
  return (
    <SessionProvider>
      <Admin />
    </SessionProvider>
  );
}
