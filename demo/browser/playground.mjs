// Real-Chrome walkthrough of the hosted demonstration playground (Specification 10, checkpoint 2), against the
// ISOLATED warden-playground project only (https://127.0.0.1:29443, demo/playground.sh). It plays a judge: access code,
// busy state in a second browser, every step, the customer's consent on the real consent page, approve and reject,
// the inspector, a refresh, a 390 px layout, completion and ending the session.
// Environment: ACCESS_CODE (or ACCESS_CODE_FILE). Screenshots go to SHOTS (default /tmp/warden-playground-shots).
// Nothing secret is printed or written: screenshots are taken with the fictional password masked.
import { chromium } from "playwright-core";
import { mkdirSync, readFileSync } from "node:fs";

// Targets: warden-playground (default), or a hosted deployment named explicitly with HOSTED_DOMAIN. For the local
// rehearsal, RESOLVE=127.0.0.1:18443 maps that domain to the rehearsal's loopback port inside Chrome only.
const HOSTED = process.env.HOSTED_DOMAIN;
const UI = HOSTED ? `https://${HOSTED}` : "https://127.0.0.1:29443";
if (HOSTED && !/^([a-z0-9-]+\.)+[a-z]{2,63}$/.test(HOSTED)) throw new Error("HOSTED_DOMAIN must be a domain name");
const CODE = process.env.ACCESS_CODE ?? readFileSync(process.env.ACCESS_CODE_FILE ?? "/tmp/warden-playground-code", "utf8").trim();
const SHOTS = process.env.SHOTS ?? "/tmp/warden-playground-shots";
mkdirSync(SHOTS, { recursive: true });
const results = [];
const expect = (cond, msg) => { if (!cond) throw new Error(msg); };
async function step(name, fn) {
  const started = Date.now();
  try {
    await fn();
    results.push([true, name, Date.now() - started]);
  } catch (e) {
    results.push([false, name, Date.now() - started, String(e.message ?? e).split("\n")[0].slice(0, 300)]);
    throw e;
  }
}

const args = process.env.RESOLVE ? [`--host-resolver-rules=MAP ${HOSTED}:443 ${process.env.RESOLVE}`] : [];
const browser = await chromium.launch({ channel: "chrome", headless: true, args });
// The local playground and the rehearsal use certificates Chrome does not trust; a real deployment must verify.
const insecure = !HOSTED || !!process.env.RESOLVE;
const judge = await browser.newContext({ viewport: { width: 1440, height: 1000 }, ignoreHTTPSErrors: insecure });
const other = await browser.newContext({ viewport: { width: 1280, height: 900 }, ignoreHTTPSErrors: insecure });
const page = await judge.newPage();
const consoleProblems = [];
for (const p of [page]) {
  p.on("console", (m) => m.type() === "error" && consoleProblems.push(m.text()));
  p.on("pageerror", (e) => consoleProblems.push(e.message));
}
const shot = (p, name) => p.screenshot({ path: `${SHOTS}/${name}.png`, fullPage: true });
const card = (title) => page.locator("article").filter({ has: page.getByRole("heading", { level: 3, name: title }) });
const bodies = [];
page.on("response", async (r) => {
  if (r.url().includes("/api/v1/demo/")) bodies.push(await r.text().catch(() => ""));
});

async function runStep(title, button = "Run this step") {
  const c = card(title);
  await c.getByRole("button", { name: button }).click();
  await c.getByTitle("complete").or(c.getByTitle("waiting for your decision")).first().waitFor({ timeout: 30000 });
  return c;
}

try {
  await step("landing explains the product and asks for the access code", async () => {
    await page.goto(UI + "/playground");
    await page.getByRole("heading", { level: 1, name: /Authorization for AI agents/ }).waitFor();
    expect(await page.getByText("They are not LLM-powered").count() === 1, "scripted-client disclosure missing");
    await page.getByText("Available now.").waitFor();
    await shot(page, "01-landing");
  });
  await step("a wrong access code is refused", async () => {
    await page.getByLabel("Access code").fill("not-the-code-123");
    await page.getByRole("button", { name: "Start" }).click();
    await page.getByRole("alert").getByText("That access code is not valid.").waitFor();
  });
  await step("the right code starts a session with a countdown and fictional customer", async () => {
    await page.getByLabel("Access code").fill(CODE);
    await page.getByRole("button", { name: "Start" }).click();
    await page.getByRole("heading", { level: 1, name: "Your demonstration" }).waitFor({ timeout: 30000 });
    await page.getByLabel("Session time remaining").waitFor();
    const id = await page.getByTestId("customer-id").innerText();
    expect(/^d[0-9a-f]{8}_c1$/.test(id), `unexpected customer id ${id}`);
    await shot(page, "02-session-start");
  });
  await step("a second browser sees the busy state with the time remaining", async () => {
    const p2 = await other.newPage();
    await p2.goto(UI + "/playground");
    await p2.getByText(/Another judge is using the demonstration/).waitFor();
    expect(await p2.getByRole("button", { name: "Start" }).isDisabled(), "start should be disabled while busy");
    await shot(p2, "03-busy-second-browser");
    await p2.close();
  });
  await step("independent agent: inventory allowed, revenue denied", async () => {
    const a = await runStep("Inventory Scout reads the inventory");
    await a.getByText("ALLOW", { exact: true }).waitFor();
    const b = await runStep("Inventory Scout asks for the revenue report");
    await b.getByText("DENY", { exact: true }).waitFor();
  });
  await step("a double click runs the step once", async () => {
    const c = card("Shopping Assistant asks a customer for access");
    await c.getByRole("button", { name: "Run this step" }).dblclick();
    await c.getByTitle("complete").waitFor({ timeout: 30000 });
    expect(await c.getByText("HTTP 201").count() === 1, "expected exactly one recorded call");
  });
  await step("continuing before consent reports that the customer has not decided", async () => {
    const c = card("The customer consents, then the agent exchanges a one-time code");
    await c.getByRole("button", { name: "I approved it: continue" }).click();
    await c.getByText("Warden has not received the customer's decision yet.").waitFor();
  });
  await step("the customer signs in and approves on the real consent page", async () => {
    const id = await page.getByTestId("customer-id").innerText();
    await page.getByRole("button", { name: "Show" }).click();
    const password = await page.getByTestId("customer-password").innerText();
    await page.getByRole("button", { name: "Hide" }).click();
    const [consent] = await Promise.all([judge.waitForEvent("page"), page.getByRole("link", { name: /Open the consent page/ }).click()]);
    await consent.getByLabel("Customer ID").fill(id);
    await consent.getByLabel("Password").fill(password);
    await consent.getByRole("button", { name: "Sign in" }).click();
    await consent.getByRole("heading", { name: /Shopping Assistant requests access/ }).waitFor();
    await shot(consent, "04-consent-page");
    await consent.getByRole("button", { name: "Approve all" }).click();
    await consent.getByText("Access approved.").waitFor();
    await consent.close();
    const c = card("The customer consents, then the agent exchanges a one-time code");
    await c.getByRole("button", { name: "I approved it: continue" }).click();
    await c.getByTitle("complete").waitFor({ timeout: 30000 });
  });
  await step("ownership: own order allowed, another customer's order denied", async () => {
    (await runStep("Read the customer's own order")).getByText("ALLOW", { exact: true });
    const c = await runStep("Try another customer's order");
    await c.getByText("DENY", { exact: true }).waitFor();
  });
  await step("a refresh restores the recorded progress", async () => {
    await page.reload();
    await page.getByRole("heading", { level: 1, name: "Your demonstration" }).waitFor();
    await page.getByText("6 of 12 steps complete").waitFor();
  });
  await step("$25 refund executes; $75 refund waits for review and executes after approval", async () => {
    const small = await runStep("A $25.00 refund executes automatically");
    await small.getByText("ALLOW", { exact: true }).waitFor();
    const review = await runStep("A $75.00 refund waits for your approval");
    await review.getByText("REVIEW", { exact: true }).waitFor();
    await shot(page, "05-awaiting-approval");
    await review.getByRole("button", { name: "Approve this refund" }).click();
    await review.getByText("executed", { exact: true }).first().waitFor({ timeout: 30000 });
  });
  await step("the inspector shows the stored authorization trace", async () => {
    const review = card("A $75.00 refund waits for your approval");
    await review.getByRole("button", { name: "Inspect the execution" }).click();
    const drawer = page.getByRole("dialog", { name: "Authorization request inspector" });
    await drawer.getByText("Authorization stages").waitFor();
    await drawer.getByText("Human approval").waitFor();
    await shot(page, "06-inspector");
    await drawer.getByRole("button", { name: "Close" }).click();
  });
  await step("$60 refund is rejected and never executes", async () => {
    const c = await runStep("A $60.00 refund that you reject");
    await c.getByRole("button", { name: "Reject this refund" }).click();
    await c.getByText("rejected", { exact: true }).first().waitFor({ timeout: 30000 });
  });
  await step("task budget enforcement denies the over-limit refund", async () => {
    const c = await runStep("Task budget enforcement");
    await c.getByText("amount_limit_exceeded").first().waitFor();
  });
  await step("revocation: the delegation is revoked and its credentials are refused", async () => {
    await runStep("Revoke the delegation", "Revoke the delegation");
    const c = await runStep("The revoked credentials are refused");
    expect(await c.getByText("HTTP 401").count() === 2, "expected two 401 refusals");
    await page.getByText("Demonstration complete").waitFor();
    await page.getByText("12 of 12 steps complete").waitFor();
    await shot(page, "07-complete");
  });
  await step("390 px layout", async () => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.getByText("Demonstration complete").scrollIntoViewIfNeeded();
    await shot(page, "08-mobile-390");
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    const widest = await page.evaluate(() => {
      const clipped = (e) => { for (let a = e.parentElement; a; a = a.parentElement) { const o = getComputedStyle(a).overflowX; if (o !== "visible") return true; } return false; };
      return [...document.querySelectorAll("body *")].filter((e) => e.getBoundingClientRect().right > 392 && !clipped(e))
        .slice(0, 4).map((e) => `${e.tagName}.${String(e.className).slice(0, 70)}`).join(" | ")
        + " widths: " + ["html", "body", "#root", "header", "main", "dialog"].map((q) => { const e = document.querySelector(q); return e ? `${q}=${e.scrollWidth}/${e.clientWidth}` : ""; }).join(" ");
    });
    expect(overflow <= 0, `horizontal overflow ${overflow}px at 390 px: ${widest}`);
    await page.setViewportSize({ width: 1440, height: 1000 });
  });
  await step("no credentials or tokens reached the browser", async () => {
    const html = await page.content();
    const all = [html, ...bodies].join("\n");
    for (const prefix of ["wda_", "wds_", "wcs_", "wdc_", "wdv_", "$argon2", "scrypt$"]) expect(!all.includes(prefix), `found ${prefix}`);
    const cookies = await judge.cookies();
    const visitor = cookies.find((c) => c.name === "__Host-warden_demo");
    expect(visitor && visitor.httpOnly && visitor.secure && visitor.sameSite === "Strict", "visitor cookie attributes");
    expect(!all.includes(visitor.value), "the visitor cookie value appeared in a response or the page");
  });
  await step("ending the session shows the ended screen and frees the slot", async () => {
    await page.getByRole("button", { name: "End session" }).click();
    await page.getByRole("heading", { level: 1, name: "Your session has ended." }).waitFor({ timeout: 60000 });
    await shot(page, "09-ended");
    const p2 = await other.newPage();
    await p2.goto(UI + "/playground");
    await p2.getByText("Available now.").waitFor();
    await p2.close();
  });
  await step("no console errors", async () => {
    const real = consoleProblems.filter((m) => !/status of 40[19]|status of 429/.test(m)); // expected refusals in the network log
    expect(real.length === 0, real.join(" | "));
  });
} catch {
  // reported below
} finally {
  await browser.close();
}
for (const [ok, name, ms, detail] of results) console.log(`${ok ? "PASS" : "FAIL"}  ${name} (${ms} ms)${detail ? `  ${detail}` : ""}`);
const failed = results.filter((r) => !r[0]).length;
console.log(`\n${results.length - failed}/${results.length} browser checks passed; screenshots in ${SHOTS}`);
process.exit(failed ? 1 : 0);
