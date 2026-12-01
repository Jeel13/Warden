# Requirements: Hosted judge demonstration (revised)

Status: **revised design for approval**. Nothing is implemented, purchased or deployed until the owner approves `design.md` §9 and explicitly authorizes provisioning.

## Goal
A controlled, access-code-protected hosted demonstration on one VM over trusted HTTPS. One judge at a time runs the guided scenarios in the browser, through the real Warden gateway and pipeline, with no Docker and no terminal. The implementation and deployment budget is 8 to 14 hours (see `tasks.md`).

**Not in this release:**
- per-visitor organizations, multi-tenant onboarding, anonymous sandbox creation;
- administrator roles for visitors;
- hosted LLM inference;
- a public gateway.

Specifications 01 to 09 and the local deployments are unchanged, except for the registry fix (R1), which applies everywhere.

## Mandatory submission requirements and optional product features
| Mandatory for the submission | Optional, not in this release |
|---|---|
| public repository, open-source license, root `.kiro`, video under 3 minutes, project description, category, Kiro write-up, testing instructions | per-visitor sandboxes, visitor administrator roles, a read-only showcase role, hosted LLM, Turnstile or CAPTCHA, multi-instance deployment, a public gateway for external agents |
| functional application or test-build access: the hosted URL from this spec (if the rules require it), with local installation as the documented alternative | |

## R0. Discovery (kept from the first revision, `design.md` §0)
The loopback assumptions and the exposure risks found:
- no administrator roles;
- the registry accepts `/internal` paths;
- independent refunds are not customer-bound in MerchantHub;
- one shared dataset;
- global reset only;
- customer identity is not session-bound;
- agents are terminal programs.

## R1. Registry hardening (mandatory everywhere)
1.1 Creating or updating an endpoint refuses a `path_template` whose first segment is `internal`, and refuses a `resource_context.context_path` that is not under `/internal/context/`. Both return 422 `invalid_destination` with a fixed message.
1.2 Existing seeded endpoints and context paths remain valid. Regression tests cover the refusals, the seeded registry and the existing registry tests.

## R2. Visitor sessions (exclusive)
2.1 **Separate from administrators.** A visitor session is a new principal type, used only by the `/api/v1/demo/*` routes.
- It is not an administrator session, so every existing administrator, agent and customer API refuses it, and it carries no administrator authority.
- Its cookie is `__Host-warden_demo`: `Secure`, `HttpOnly`, `SameSite=Strict`, `Path=/`. It holds a random 256-bit token, stored as a hash only. CSRF uses an HMAC token, and the Origin check uses the same exact-Origin rule as the administrator APIs.

2.2 **Acquisition.** `POST /api/v1/demo/session` takes `{"access_code"}`.
- The code is compared in constant time against a scrypt hash from the environment (`DEMO_ACCESS_CODE_HASH`).
- Attempts are limited by the proxy and by a process-level failure counter.
- Acquisition is atomic: at most one session is in a non-terminal state, enforced by a partial unique index and a serializing lock row.
- If another session is live, the answer is 409 `demo_busy` with the time remaining and no other information.

2.3 **Lifetime.** 30 minutes absolute and 10 minutes idle (both configurable). `POST /api/v1/demo/session/end` ends the session explicitly. An expired or ended session is refused on every route with 401 `demo_session_ended`.

2.4 **Fresh state per session, with no database reset.** Each session gets:
- new fictional MerchantHub customers and orders, created through a service-credential internal route;
- new agent credentials, a new delegation and new tasks.

The demo organization, registry, agents and policies are shared and read-only for visitors. Nothing in a session can change them, because no visitor route exists for that. No public route resets anything.

2.5 **Cleanup when a session ends, expires or is found stale at the next acquisition.**
- Revoke the session's agent credentials (by ID), delegations and tasks.
- Reject the session's pending approvals, with the note "demo session ended", through the existing reject path, so they can never execute later.
- Suspend the session's MerchantHub customers. This is idempotent, and is retried at the next acquisition if MerchantHub is unavailable.
- Executing approvals and unknown outcomes are left as recorded. They affect only that session's own orders.

2.6 **Isolation of history.** Visitors can read only the evidence the current session produced: its gateway requests, approvals and audit events, its delegation and tasks. Earlier sessions are visible only to the owner, through the SSH tunnel.

## R3. Browser playground (deterministic)
3.1 **Scenarios.** The page `/playground` runs, in order:
1. Inventory Scout reads inventory.
2. Inventory Scout is denied revenue.
3. Shopping Assistant requests delegation.
4. The customer signs in and consents on the real consent page, with the session's fictional customer credentials shown to the visitor.
5. The agent exchanges the code.
6. Shopping Assistant reads the owned order.
7. It is denied another customer's order.
8. A task-scoped 2500-cent refund executes.
9. A 7500-cent refund requires review, and the visitor **approves** it.
10. A second 6000-cent review request, which the visitor **rejects**.
11. A refund over the task's limit is denied.
12. The visitor revokes the delegation: in the playground (operator path) or on the customer page.
13. The revoked credentials are refused.
14. The visitor inspects each decision (trace, evidence, execution).

3.2 **Fixed operations only.** The runner executes only these fixed operations over real HTTP to Warden's own gateway and agent APIs, with the session's credentials, which stay in backend memory and never reach the browser.
- There is no arbitrary forwarding, path, method, body, credential or shell input. Step parameters are fixed server-side.
- Approve, reject and revoke act only on IDs recorded for the current session. They go through the existing services (`execute_approval`, `reject_approval`, `revoke_delegation`) under a dedicated, password-less demo-operator administrator identity that cannot sign in.

3.3 **Results.** Each step returns Warden's actual structured response: HTTP status, decision or reason code, execution status, request ID, approval ID. The playground shows these and links to a session-scoped request inspector that reuses the existing inspector view. No outcome is computed or invented.

3.4 **Execution.** Steps run one at a time per session (an in-process lock; the backend runs one worker). They are bounded by timeouts, are never retried as mutations, and show unknown outcomes as unknown.

## R4. Ingress, TLS and hosting
4.1 **Public surface:** only nginx on ports 80 and 443, with a trusted Let's Encrypt certificate for the configured domain.
- Port 80 serves ACME challenges and redirects.
- Any other Host gets a closed connection.
- The raw-path refusal and the `/gateway` 404 are kept.
- PostgreSQL, MerchantHub and the backend are unpublished.

4.2 **Exact configuration.** `ADMIN_ALLOWED_ORIGINS=https://<domain>` and the consent URL on that domain. No CORS. HSTS for the domain.

4.3 **Rate limits:** session acquisition, playground steps, customer sign-in and general API traffic, plus per-IP connection limits. The existing 64 KiB body cap and the timeouts stay.

4.4 **Owner access only through an SSH tunnel.** Owner sign-in (`/api/v1/auth/login`) is allowed only from loopback, and SSH is limited to the owner's IP. Owner CLI commands are `demo-session status` and `force-end`, and rotating the access code.

4.5 **Platform.** Lightsail Linux, 4 GB and 2 vCPU, in a US West region (subject to availability), with a dedicated `warden-hosted` Compose project.
- Fresh secrets are generated on the server; nothing is reused from development or the demo projects.
- Containers get restart policies, log rotation and memory limits.
- Bootstrap, certificates, backup and restore, update and rollback, recovery and teardown are documented.

Nothing is provisioned before explicit owner authorization.

## R5. Verification
- **Backend tests:**
  - the registry `/internal` refusal;
  - every existing administrator and customer API refuses the visitor cookie;
  - exclusive acquisition, including concurrent acquisition attempts;
  - busy state;
  - wrong access codes and their rate limiting;
  - expiry (absolute and idle) and explicit end;
  - cleanup effects (credentials revoked, pending approvals rejected and never executable, customers suspended);
  - a stale-session takeover after a simulated crash;
  - cross-session access (a session cannot read or act on another session's requests, approvals or delegation);
  - scoped approve, reject and revoke;
  - no credentials or tokens in any response, page or log;
  - fixed operations only;
  - results identical to the `api_requests` records.
- **Ingress, against the deployed URL:** the raw-socket suite with TLS verification, plus HTTPS cookie, Origin and CSRF behavior, unknown Host, ports 80 and 443 only (external port scan), and owner sign-in refused publicly.
- **Browser:** a real-Chrome walkthrough of the playground on the deployed URL, a second browser seeing "busy", and the 390 px layout.
- **Regression:** the existing backend, MerchantHub and frontend suites, the guided demo and `test-web`.
