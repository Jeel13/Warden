# Security model

Warden is a hackathon MVP for local evaluation. This document describes what it defends against, how it does so, and what remains unresolved. It is **not production ready**, and no public deployment has been made or assessed.

## Reporting
Contact: `jeel3113@gmail.com`. Please do not open public issues for vulnerabilities.

## Threat model
**Assets:**
- customers' business data and money (refunds);
- the upstream service credential;
- agent, administrator and customer credentials;
- policy integrity;
- the audit record.

**Adversaries:**
- a malicious or confused agent, including an LLM steered by prompt injection;
- an agent holding a stolen or expired credential;
- a curious customer;
- a cross-site attacker targeting a signed-in administrator;
- a network client probing paths and encodings.

**Trusted:**
- the Warden process;
- PostgreSQL;
- MerchantHub's internal context, entitlement and identity endpoints (reached with the service credential);
- the operator who holds `.env`.

**Untrusted:**
- every agent request (path, query, headers, body);
- every model output;
- every browser request;
- upstream response bodies, which are bounded and parsed strictly, and never trusted for authority.

## Authentication and authorization separation
- **Agents:** `Authorization: Bearer` credentials only. Cookies never authenticate agents, and agent credentials are refused by administrator and customer APIs.
- **Administrators:** HttpOnly `SameSite=Strict` session cookie (`Secure` and `__Host-` in production). Every state-changing request needs the CSRF token and an allowed `Origin`. Sign-in is rate-limited (in process).
- **Customers:** a separate session bound to one consent session, created only from a verified identity assertion.
- **Authorization:** authentication only identifies the caller. Effective authority is the intersection of:
  - organization policy;
  - agent state;
  - current customer entitlements;
  - delegation and task scope and budgets;
  - trusted resource ownership.

## Credential lifecycle
- Opaque tokens with at least 256 bits of randomness, shown once, stored as SHA-256 hashes, with bounded lifetimes and revocation that takes effect on the next request.
- Credential purposes form a hierarchy: independent, then bootstrap, then delegated, then task. A bootstrap credential can only request delegation, and a task credential is narrower than its delegation.
- One-time consent codes are single use, expire after 60 s, and are bound to the initiating credential and consent session.

## Request validation
- **Raw path:** the path is parsed before decoding. Dot segments, encoded separators, double slashes, query strings and unregistered method and path combinations are rejected.
- **Bodies:** strict JSON (duplicate keys rejected), bounded size, the registered schema, positive integer amounts and a currency.
- **Idempotency:** budget-consuming operations require an `Idempotency-Key`.

## Upstream destination restrictions
- **Origin:** only `MERCHANTHUB_BASE_URL` is reachable, and the stored origin is re-checked before every call.
- **Path:** the upstream path is rendered from the registered template and validated parameters.
- **Client:** redirects are disabled, environment proxies are ignored, connections, timeouts and response sizes are bounded, and responses must be JSON.
- **Headers:** outgoing headers are constructed from scratch, so incoming authorization and identity headers are never forwarded.
- **Frontend:** the frontend servers never forward gateway traffic and refuse ambiguous paths before proxying (see [architecture](docs/architecture.md#frontend-proxy-vulnerability-and-fix)).

## Customer ownership verification
Ownership comes from MerchantHub's trusted context endpoint. Delegated requests for a resource not owned by the delegated customer are denied, with the same answer as a missing resource. MerchantHub re-checks ownership and its business invariants when executing.

## Delegation and task boundaries
- Delegations carry the consented operations, resources, budget, per-operation limit and lifetime, and can never be expanded.
- Tasks are narrower and short-lived. Budget-consuming operations require a task.
- Reservations lock the delegation, then the task, in PostgreSQL before dispatch. Counters can never go negative.

## Approval immutability
- **Binding:** an approval binds the exact validated request, the principal, credential, delegation, task, policy snapshot and review requirements under a hash. The decision endpoints accept only an optional note.
- **Execution:** approval re-runs every check against current state. Expiry, revocation, a changed policy or review requirement, ownership and budget all prevent execution.
- **Claim:** claims are serialized, so an approval is approved at most once. Agents get only an identifier that is useless without their own credential.

## Idempotency and concurrency
- **Scope and keys:** one logical operation per (organization, agent, delegation, operation, client key), with stable upstream idempotency keys.
- **Legacy scope:** reservations made before the Specification 07 scope change carry a task-inclusive legacy scope. Duplicate checks compute it for the current task, the no-task form and every task of the same delegation that holds a reservation. A retry of such an operation is therefore a duplicate or a conflict through any task. This was resolved in the release-readiness review, with regression tests for both the same-task and the cross-task case.
- **Concurrency:** concurrent duplicates and competing approvals were tested with real PostgreSQL row locks.
- **Outcomes:** an ambiguous timeout retains the reservation as *unknown*, and nothing ambiguous is retried automatically.
- **Guarantee:** this is controlled, at-most-once dispatch per logical operation inside Warden, **not an exactly-once guarantee** end to end.

## Audit limitations
Decisions, mutations, approvals and settlements are audited with request IDs, reason codes and policy versions. The audit log is append-only **through the application interface only**: the runtime database role can still modify rows, and nothing makes it tamper-evident. Metadata is validated at write time, and secret-looking keys are also redacted on read.

## Secret handling
- **Configuration:** secrets come from `.env`, which is ignored by Git. `.env.example` has placeholders only, which are rejected at startup.
- **Logs:** never contain tokens, passwords, keys, request bodies or query strings.
- **Per service:**
  - only the on-demand tools receive the PostgreSQL administrator credentials;
  - only `merchant-hub-provision` and the tests receive the demo customer passwords;
  - Warden holds only the identity *verify* key, and MerchantHub only the signing key.
- **TLS:** the self-signed evaluation key is generated into a Docker volume, never into the repository or an image.
- **LLM agent:** credentials stay in its tool executor and are never part of prompts, tool descriptions or tool results (tested).
- **Repository check:** Git history and tracked files were scanned for every `.env` value, PEM blocks, agent token patterns and cloud keys, with no findings (Specification 09).

## Deployment assumptions
- **Network:** local evaluation on loopback. PostgreSQL and MerchantHub are on a private network with no host ports.
- **Evaluation stack:** the production-mode demo (`warden-demo`) uses a self-signed certificate for the dashboard. Its gateway port is plain HTTP on loopback.
- **Real deployment:** would need trusted TLS for both origins, a secrets manager, a reviewed reverse proxy, backups, monitoring and a separate security assessment.

## Unresolved limitations
- No production-grade OAuth 2.0 or OpenID Connect integration. The consent flow is a simplified, purpose-built design.
- One configured identity provider.
- A single shared privileged upstream service credential, which allows asserting any customer identity to MerchantHub.
- No automatic crash reconciliation for `unknown` or `dispatching` outcomes, or for `executing` approvals.
- No verified multi-worker deployment. Row locks serialize across connections, but only one process was tested.
- In-process login rate limiting, which resets on restart and is not shared between workers.
- No production-scale performance verification.
- Limited management pagination: the UI shows at most 100 agents, services, policies, delegations and tasks.
- No tamper-proof audit storage.
- The evaluation TLS certificate is self-signed. HSTS is short (300 s) and loopback-only.
