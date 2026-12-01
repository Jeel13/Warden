// Drives the installed Google Chrome (playwright-core, channel "chrome") against an ISOLATED project: by default the
// dev-server stack of demo/browser/stack.sh (http://127.0.0.1:15173, backend :18000), or with UI_URL and API_URL the
// production-served warden-demo project (https://127.0.0.1:28443, backend http://127.0.0.1:28000). Never the
// development stack: it executes a real (simulated) refund on the isolated MerchantHub.
// Environment: ADMIN_USERNAME, ADMIN_PASSWORD, CUSTOMER_PASSWORD (customer_001). Screenshots go to SHOTS (default /tmp).
import { chromium } from "playwright-core";
import { mkdirSync } from "node:fs";

const UI = process.env.UI_URL ?? "http://127.0.0.1:15173";
const API = process.env.API_URL ?? "http://127.0.0.1:18000";
// Only the isolated projects: warden-browser (dev server, 15173/18000) or warden-demo (production server, 28443/28000).
const ISOLATED = [["http://127.0.0.1:15173", "http://127.0.0.1:18000"], ["https://127.0.0.1:28443", "http://127.0.0.1:28000"]];
if (!ISOLATED.some(([u, a]) => u === UI && a === API)) throw new Error("refusing: browser checks run only against an isolated project");
const SHOTS = process.env.SHOTS ?? "/tmp/warden-browser-shots";
mkdirSync(SHOTS, { recursive: true });
const { ADMIN_USERNAME, ADMIN_PASSWORD, CUSTOMER_PASSWORD } = process.env;

const results = [];
const secrets = new Set([ADMIN_PASSWORD, CUSTOMER_PASSWORD]);
async function step(name, fn) {
  const started = Date.now();
  try {
    await fn();
    results.push([true, name, Date.now() - started]);
  } catch (e) {
    results.push([false, name, Date.now() - started, String(e.message ?? e).split("\n")[0].slice(0, 300)]);
  }
}
const expect = (cond, msg) => { if (!cond) throw new Error(msg); };
const key = () => "browser-" + Math.random().toString(16).slice(2);

// ---------------------------------------------------------------- agent-side HTTP (scripted, not a browser)
async function agentCall(method, path, token, body, headers = {}) {
  const r = await fetch(API + path, { method, headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json", ...headers },
    body: body === undefined ? undefined : JSON.stringify(body) });
  const text = await r.text();
  return { status: r.status, body: text ? JSON.parse(text) : null };
}

const browser = await chromium.launch({ channel: "chrome", headless: true });
// The production evaluation server uses a self-signed loopback certificate.
const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, ignoreHTTPSErrors: UI.startsWith("https:") });
const page = await context.newPage();
const consoleMessages = [];
page.on("console", (m) => consoleMessages.push(`${m.type()}: ${m.text()}`));
page.on("pageerror", (e) => consoleMessages.push(`pageerror: ${e.message}`));
const shot = (name) => page.screenshot({ path: `${SHOTS}/${name}.png`, fullPage: true });
const heading = (text) => page.getByRole("heading", { level: 1, name: text });
let csrf = null;
const admin = async (method, path, body) => {
  const r = await context.request.fetch(UI + path, { method, headers: { Origin: UI, "X-CSRF-Token": csrf ?? "", "Content-Type": "application/json" },
    data: body === undefined ? undefined : JSON.stringify(body) });
  return { status: r.status(), body: await r.json().catch(() => null) };
};

// ---------------------------------------------------------------- 1. sign-in, deep link, navigation
await step("deep link while signed out shows sign-in; wrong password is refused", async () => {
  await page.goto(UI + "/agents");
  await page.getByLabel("Username").fill(ADMIN_USERNAME);
  await page.getByLabel("Password").fill("wrong-password-123");
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.getByRole("alert").filter({ hasText: "Sign-in failed" }).waitFor();
});
await step("sign-in returns to the deep-linked page", async () => {
  await page.getByLabel("Password").fill(ADMIN_PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await heading("Agents").waitFor();
  expect(new URL(page.url()).pathname === "/agents", "stayed on /agents");
  csrf = (await (await context.request.get(UI + "/api/v1/auth/me")).json()).csrf_token;
  await shot("01-agents");
});
await step("sidebar navigation reaches every section", async () => {
  for (const [label, title] of [["Overview", "Overview"], ["Requests", "Gateway requests"], ["Approvals", "Approvals"], ["Audit logs", "Audit logs"],
    ["Agents", "Agents"], ["Services", "Services"], ["Policies", "Policies"], ["Delegations", "Delegations"], ["Task grants", "Task grants"]]) {
    await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: label, exact: false }).first().click();
    await heading(title).waitFor();
  }
});
await step("refresh keeps the page and session", async () => {
  await page.goto(UI + "/services");
  await page.reload();
  await heading("Services").waitFor();
  await page.getByRole("cell", { name: "merchanthub" }).first().waitFor();
});
await step("health indicators show API and database", async () => {
  const health = page.getByLabel("Backend health");
  await health.getByText("API").waitFor();
  expect((await health.locator(".bg-emerald-400").count()) === 2, "both healthy");
});
await step("empty states: no requests, no pending approvals, no delegations yet", async () => {
  await page.goto(UI + "/requests");
  await page.getByText("No gateway requests have been recorded yet").waitFor();
  await page.goto(UI + "/approvals");
  await page.getByText("Nothing is waiting for review.").waitFor();
  await page.goto(UI + "/delegations");
  await page.getByText("No delegations.").waitFor();
  await page.goto(UI + "/");
  await page.getByText("No original requests in this window.").first().waitFor();
  await shot("02-overview-empty");
});

// ---------------------------------------------------------------- 2. agent registration and credential issuance
let botToken = null;
await step("register an agent", async () => {
  await page.goto(UI + "/agents");
  await page.getByRole("button", { name: "Register agent" }).click();
  await page.getByLabel("Name").fill("Browser Bot");
  await page.getByLabel("Type").selectOption("independent");
  await page.getByRole("button", { name: "Register", exact: true }).click();
  await heading(/Browser Bot/).waitFor();
});
await step("issue a credential: shown once, with copy, then gone", async () => {
  await page.getByRole("button", { name: "Issue credential" }).click();
  await page.getByLabel("Label (optional)").fill("browser-check");
  await page.getByRole("button", { name: "Issue", exact: true }).click();
  const token = await page.getByTestId("issued-token").textContent();
  expect(token?.startsWith("wda_"), "token shown");
  botToken = token;
  secrets.add(token);
  await page.getByText("It is shown only once").waitFor();
  await shot("03-credential-issued");
  await page.getByRole("button", { name: "I have stored it" }).click();
  await page.getByRole("cell", { name: "browser-check" }).waitFor();
  expect(!(await page.content()).includes(token), "token not in the DOM after closing");
  const storage = await page.evaluate(() => JSON.stringify({ l: { ...localStorage }, s: { ...sessionStorage } }));
  expect(storage === '{"l":{},"s":{}}', "no browser storage used: " + storage);
  expect(!page.url().includes(token), "token not in URL");
});
await step("revoking a credential requires confirmation", async () => {
  await page.getByRole("button", { name: "Revoke", exact: true }).last().click();
  await page.getByRole("dialog", { name: "Revoke credential" }).waitFor();
  await page.getByRole("dialog", { name: "Revoke credential" }).getByRole("button", { name: "Revoke credential" }).click();
  await page.getByRole("cell", { name: "revoked" }).waitFor();
  const r = await agentCall("GET", "/gateway/merchanthub/products", botToken);
  expect(r.status === 401, "revoked credential refused at the gateway: " + r.status);
});

// ---------------------------------------------------------------- 3. traffic, customer consent (browser), delegated task
let scout, boot, delegated, task, consentId, pendingBig, pendingOther;
await step("independent traffic: allowed, denied and rejected requests", async () => {
  const agents = (await admin("GET", "/api/v1/agents?limit=100")).body;
  const byName = Object.fromEntries(agents.map((a) => [a.name, a]));
  scout = (await admin("POST", `/api/v1/agents/${byName["Inventory Scout"].id}/credentials`, { label: "browser-scout", ttl_seconds: 3600 })).body.token;
  boot = (await admin("POST", `/api/v1/agents/${byName["Shopping Assistant"].id}/credentials`, { label: "browser-boot", ttl_seconds: 3600 })).body.token;
  secrets.add(scout); secrets.add(boot);
  expect((await agentCall("GET", "/gateway/merchanthub/products", scout)).status === 200, "allow");
  expect((await agentCall("GET", "/gateway/merchanthub/orders/1042", scout)).status === 403, "deny");
  // fetch() normalizes dot segments client-side, so use an unregistered route for "rejected before a decision".
  const rejected = await agentCall("GET", "/gateway/merchanthub/no-such-endpoint", scout);
  expect(rejected.status === 404, "rejected " + rejected.status);
});
await step("customer signs in and approves consent in the browser", async () => {
  const r = await agentCall("POST", "/api/v1/agent/delegation-requests", boot, { service_slug: "merchanthub",
    operations: ["products.read", "orders.read", "orders.tracking", "orders.refund"], limits: { budget_cents: 20000, max_amount_cents: 20000 }, ttl_seconds: 3600 });
  expect(r.status === 201, "delegation request " + r.status + " " + JSON.stringify(r.body) + " boot=" + typeof boot + (boot ?? "").slice(0, 4));
  consentId = r.body.id;
  const customer = await browser.newContext({ viewport: { width: 1280, height: 900 }, ignoreHTTPSErrors: UI.startsWith("https:") });
  const cp = await customer.newPage();
  await cp.goto(`${UI}/consent/${consentId}`);
  await cp.getByLabel(/customer id/i).fill("customer_001");
  await cp.getByLabel(/password/i).fill(CUSTOMER_PASSWORD);
  await cp.getByRole("button", { name: /sign in/i }).click();
  await cp.getByText("requests access").waitFor();
  await cp.screenshot({ path: `${SHOTS}/04-consent.png`, fullPage: true });
  await cp.getByRole("button", { name: "Approve all" }).click();
  await cp.getByText("Access approved").waitFor();
  await customer.close();
  const pickup = await agentCall("GET", `/api/v1/agent/delegation-requests/${consentId}`, boot);
  const ex = await agentCall("POST", `/api/v1/agent/delegation-requests/${consentId}/exchange`, boot, { code: pickup.body.authorization_code });
  expect(ex.status === 201, "exchange " + ex.status);
  delegated = ex.body;
  secrets.add(delegated.token);
  const t = await agentCall("POST", "/api/v1/agent/task-grants", delegated.token, { operations: ["orders.read", "orders.refund"],
    resource_constraints: { order: ["1042"] }, limits: { budget_cents: 10000, max_amount_cents: 10000 }, max_budget_operations: 2 });
  expect(t.status === 201, "task " + t.status);
  task = t.body;
  secrets.add(task.token);
  const refund = (amount) => agentCall("POST", "/gateway/merchanthub/orders/1042/refund", task.token, { amount_cents: amount, currency: "USD" }, { "Idempotency-Key": key() });
  expect((await refund(2500)).status === 201, "direct refund 2500");
  pendingBig = await refund(7500);
  pendingOther = await refund(6000);
  expect(pendingBig.status === 202 && pendingOther.status === 202, "two pending approvals");
});

// ---------------------------------------------------------------- 4. approvals
await step("overview shows real counts and pending approvals", async () => {
  await page.goto(UI + "/");
  await page.getByText("Original requests").waitFor();
  await page.getByRole("link", { name: /Pending approvals\s*2/ }).waitFor();
  await page.getByRole("img", { name: /Requests per hour/ }).waitFor();
  await shot("05-overview");
});
await step("approve and execute the 7500 refund", async () => {
  await page.goto(`${UI}/approvals/${pendingBig.body.approval_id}`);
  await page.getByLabel("Refund amount").filter({ hasText: "75.00 USD" }).waitFor();
  await page.getByText("This is a snapshot from when the agent asked").waitFor();
  const approve = page.getByRole("button", { name: "Approve and execute" });
  await approve.dblclick(); // a double click must submit once
  await page.getByText("Approved and executed once").waitFor();
  await page.getByRole("navigation", { name: "Main" }).getByLabel("1 pending").waitFor(); // the sidebar count follows the decision
  await shot("06-approval-executed");
  const detail = (await admin("GET", `/api/v1/approvals/${pendingBig.body.approval_id}`)).body;
  expect(detail.status === "executed" && detail.upstream_status === 201, "executed once");
});
await step("reject the 6000 refund", async () => {
  await page.goto(`${UI}/approvals/${pendingOther.body.approval_id}`);
  await page.getByLabel(/Note/).fill("not eligible (browser check)");
  await page.getByRole("button", { name: "Reject" }).click();
  await page.getByText("An administrator rejected it").waitFor();
  await page.goto(UI + "/approvals?status=rejected");
  await page.getByRole("cell", { name: "orders.refund" }).first().waitFor();
});

// ---------------------------------------------------------------- 5. request inspector and audit
await step("request inspector: approval execution with stages", async () => {
  const detail = (await admin("GET", `/api/v1/approvals/${pendingBig.body.approval_id}`)).body;
  await page.goto(`${UI}/approvals/${pendingBig.body.approval_id}`);
  await page.getByRole("link", { name: detail.execution_request_id.slice(0, 8) }).click();
  await page.getByText("This record is the execution of an approved request").waitFor();
  const stages = page.getByRole("list", { name: "Authorization stages" });
  await stages.getByText("Human approval").waitFor();
  expect((await stages.getByText("passed").count()) >= 8, "recorded passes shown");
  await page.getByText("Yes. The upstream service received the request").waitFor();
  await shot("07-inspector-execution");
});
await step("request inspector: denied request shows the failing stage", async () => {
  await page.goto(UI + "/requests?decision=DENY");
  await page.getByRole("cell", { name: /no_applicable_policy/ }).first().click();
  await page.getByText("Policy evaluation").waitFor();
  await page.getByRole("list", { name: "Authorization stages" }).getByText("failed").waitFor();
  await page.getByText("No. Nothing was sent").waitFor();
  await shot("08-inspector-denied");
});
await step("request filters and origin separation", async () => {
  await page.goto(UI + "/requests");
  await page.getByLabel("Origin").selectOption("approval_execution");
  await page.waitForURL(/origin=approval_execution/);
  await page.getByRole("cell", { name: "approval execution" }).first().waitFor();
  const rows = await page.getByRole("table", { name: "Gateway requests" }).getByRole("row").count();
  expect(rows === 2, `one execution row plus header (got ${rows})`);
});
await step("audit filtering and event detail", async () => {
  await page.goto(UI + "/audit");
  await page.getByLabel("Category").selectOption("approval");
  await page.waitForURL(/category=approval/);
  await page.getByRole("cell", { name: /approval\.executed/ }).first().click();
  await heading(/approval\.executed/).waitFor();
  await page.getByText("Metadata and details are sanitized").waitFor();
  await page.goto(UI + "/audit?event_type=gateway.execution_unknown");
  await page.getByText("No audit events match.").waitFor();
  await shot("09-audit");
});

// ---------------------------------------------------------------- 6. delegations and tasks
await step("delegation shows customer, consumed budget and the boundary note", async () => {
  await page.goto(UI + "/delegations");
  await page.getByRole("cell", { name: "customer_001" }).first().click();
  await page.getByText("A delegation is an upper bound").first().waitFor();
  await page.getByText("100.00 USD").first().waitFor(); // consumed 2500 + 7500
  await shot("10-delegation");
});
await step("an exhausted task explains why it cannot authorize more", async () => {
  await page.goto(`${UI}/task-grants/${task.id}`);
  await page.getByText(/budget-consuming operations of this task are used/).waitFor();
  expect((await page.getByRole("button", { name: /expand|increase|grant/i }).count()) === 0, "no controls that widen a task");
});

// ---------------------------------------------------------------- 7. policies: edit and version conflict
await step("edit a policy (new version)", async () => {
  const p = (await admin("GET", "/api/v1/policies?limit=100")).body.find((x) => x.name === "inventory-scout-read");
  await page.goto(`${UI}/policies/${p.id}/edit`);
  await page.getByLabel("Description").fill("Inventory Scout may read the catalogue and inventory (edited in the browser).");
  await page.getByRole("button", { name: `Save as v${p.version + 1}` }).click();
  await page.waitForURL(new RegExp(`/policies/${p.id}$`));
  await page.getByText(`v${p.version + 1}`, { exact: true }).first().waitFor();
  expect((await admin("GET", `/api/v1/policies/${p.id}`)).body.version === p.version + 1, "saved as the next version");
});
await step("a version conflict keeps the draft and overwrites nothing", async () => {
  const p = (await admin("GET", "/api/v1/policies?limit=100")).body.find((x) => x.name === "inventory-scout-read");
  await page.goto(`${UI}/policies/${p.id}/edit`);
  await page.getByLabel("Description").fill("my draft");
  const other = await admin("PATCH", `/api/v1/policies/${p.id}`, { expected_version: p.version, description: "changed by another administrator" });
  const fresh = (await admin("GET", `/api/v1/policies/${p.id}`)).body;
  expect(other.status === 200, `concurrent change ${other.status}: listed v${p.version}, current v${fresh.version}`);
  await page.getByRole("button", { name: `Save as v${p.version + 1}` }).click();
  await page.getByText("Another administrator saved version").waitFor();
  expect((await page.getByLabel("Description").inputValue()) === "my draft", "draft kept");
  const now = (await admin("GET", `/api/v1/policies/${p.id}`)).body;
  expect(now.description === "changed by another administrator", "nothing overwritten");
  await shot("11-policy-conflict");
  await page.getByRole("button", { name: /Discard my draft/ }).click();
  expect((await page.getByLabel("Description").inputValue()) === "changed by another administrator", "reloaded");
});
await step("invalid policy definitions show the backend's validation message", async () => {
  await page.goto(UI + "/policies/new");
  await page.getByLabel("Name").fill("browser-invalid");
  await page.getByLabel("Rules (JSON)").fill('[{"id": "x", "effect": "maybe", "conditions": []}]');
  await page.getByRole("button", { name: "Create policy" }).click();
  await page.getByRole("alert").filter({ hasText: "The server rejected the policy" }).waitFor();
});

// ---------------------------------------------------------------- 8. services
await step("service endpoints show read-only schema, context and controls", async () => {
  await page.goto(UI + "/services");
  await page.getByRole("cell", { name: "MerchantHub" }).first().click();
  await page.getByRole("button", { name: "orders.refund" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByText("Execution controls (read-only)").waitFor();
  await dialog.getByText("amount_cents").first().waitFor();
  await dialog.getByText("cannot be changed after registration").waitFor();
  await shot("12-endpoint");
  await dialog.getByRole("button", { name: "Close" }).click();
});

// ---------------------------------------------------------------- 9. customer revocation (browser)
await step("customer revokes the delegation on the customer page", async () => {
  const customer = await browser.newContext({ ignoreHTTPSErrors: UI.startsWith("https:") });
  const cp = await customer.newPage();
  await cp.goto(`${UI}/customer`);
  await cp.getByLabel(/customer id/i).fill("customer_001");
  await cp.getByLabel(/password/i).fill(CUSTOMER_PASSWORD);
  await cp.getByRole("button", { name: /sign in/i }).click();
  await cp.getByRole("button", { name: /revoke/i }).first().click();
  await cp.getByText(/revoked/i).first().waitFor();
  await customer.close();
  const r = await agentCall("GET", "/gateway/merchanthub/orders/1042", delegated.token);
  expect(r.status === 401, "delegated credential refused after revocation: " + r.status);
  await page.goto(`${UI}/delegations/${delegated.delegation_id}`);
  await page.getByText("revoked").first().waitFor();
});

// ---------------------------------------------------------------- 10. loading, error, session expiry, narrow layout
await step("loading state is shown while data loads", async () => {
  await page.route("**/api/v1/dashboard/summary*", async (route) => { await new Promise((r) => setTimeout(r, 1500)); await route.continue(); });
  await page.goto(UI + "/");
  await page.getByRole("status").first().waitFor();
  await shot("13-loading");
  await page.unroute("**/api/v1/dashboard/summary*");
});
await step("backend failure shows the error state with code and request ID", async () => {
  await page.goto(UI + "/requests/00000000-0000-4000-8000-000000000000");
  await page.getByRole("alert").filter({ hasText: "Not found in this organization." }).waitFor();
  await page.getByRole("alert").getByText(/request [0-9a-f-]{36}/).waitFor();
  await page.goto(UI + "/no-such-page");
  await heading("Not found").waitFor();
});
await step("narrow viewport: navigation drawer and readable overview", async () => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(UI + "/");
  await page.getByRole("button", { name: "Open navigation" }).click();
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Approvals" }).click();
  await heading("Approvals").waitFor();
  await shot("14-narrow");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1), "no horizontal page overflow");
  await page.setViewportSize({ width: 1440, height: 900 });
});
await step("an ended session shows the session-expired sign-in", async () => {
  await admin("POST", "/api/v1/auth/logout");
  await page.goto(UI + "/requests");
  await page.getByText("Your session has expired").or(page.getByLabel("Username")).first().waitFor();
  await page.getByLabel("Username").fill(ADMIN_USERNAME);
  await page.getByLabel("Password").fill(ADMIN_PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await heading("Gateway requests").waitFor();
});
await step("expiry during use: a 401 from any admin API returns to sign-in", async () => {
  csrf = (await (await context.request.get(UI + "/api/v1/auth/me")).json()).csrf_token;
  await admin("POST", "/api/v1/auth/logout");
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Agents" }).click();
  await page.getByText("Your session has expired").waitFor();
  await shot("15-expired");
  await page.getByLabel("Username").fill(ADMIN_USERNAME);
  await page.getByLabel("Password").fill(ADMIN_PASSWORD);
  await page.getByRole("button", { name: "Sign in" }).click();
  await heading("Agents").waitFor();
});
await step("sign out", async () => {
  await page.getByRole("button", { name: "Sign out" }).click();
  await page.getByLabel("Username").waitFor();
  expect((await context.request.get(UI + "/api/v1/auth/me")).status() === 401, "session ended server-side");
});
await step("no secrets in the console, no page errors", async () => {
  const leaked = consoleMessages.filter((m) => [...secrets].some((s) => s && m.includes(s)));
  expect(leaked.length === 0, "secret in console");
  const errors = consoleMessages.filter((m) => m.startsWith("pageerror"));
  expect(errors.length === 0, errors.join(" | "));
});

await browser.close();
let failed = 0;
for (const [ok, name, ms, why] of results) {
  if (!ok) failed++;
  console.log(`${ok ? "PASS" : "FAIL"}  ${name} (${ms} ms)${why ? `\n      ${why}` : ""}`);
}
console.log(`${results.length - failed}/${results.length} browser checks passed; screenshots in ${SHOTS}`);
process.exit(failed ? 1 : 0);
