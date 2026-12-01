# Tasks: Hosted judge demonstration (revised)

**Checkpoints 1 to 3 (tasks 1 to 8) complete and verified locally.** Checkpoint 4 (task 9, then 10) needs explicit authorization. Infrastructure is provisioned only in task 9, after explicit authorization. One task at a time, each verified before it is marked done. Use Python for edits.

Estimate: 11.5 to 14 hours for the full interactive design, at the top of the 8 to 14 hour budget. The fallback below takes 6 to 7.5 hours.

| # | Task | Estimate | Status |
|---|---|---|---|
| 1 | Registry `/internal` refusal (create and update) with regression tests. (R1) | 0.5 h | Done |
| 2 | MerchantHub `POST /internal/demo-fixtures` (customers, orders from a sequence, c1 password) and `/suspend`, service credential only, with MerchantHub tests. (R2.4, R2.5) | 1.25 h | Done |
| 3 | Visitor session core: migration `0010_demo_sessions`, `demo_lock`; access-code scrypt check and failure counter; cookie, CSRF and Origin; acquire, end and expiry (absolute and idle); stale takeover; cleanup (Warden and MerchantHub parts, resumable); seeded password-less `demo-operator`; owner CLI (`session-status`, `force-end`, `rotate-code`). Tests: concurrent acquisition, busy, expiry, cleanup effects, crash takeover, admin and customer APIs refusing the visitor cookie. (R2) | 3 h | Done |
| 4 | Playground runner and visitor routes: fixed step enum (shared with `guided_demo.py` logic), in-memory tokens, per-session lock, verbatim results and `request_ids`; scoped approve, reject and revoke through existing services; session-scoped inspector, approvals and budget summary (builder factored from `router_admin`). Tests: cross-session access, fixed operations only, results match `api_requests`, no credentials in any response. (R3, R2.6) | 3 h | Done |
| 5 | Frontend `/playground` (access code, busy, steps, results, approve and reject, revoke, inspector reuse, countdown, end) and the customer page organization fix. Type check and build. (R3) | 2 h | Done |
| 6 | Hosted ingress and Compose: `nginx.hosted.conf.template` (exact Host, 444, ACME and redirect, rate limits, owner login loopback-only, HSTS), `docker-compose.hosted.yml` (restart, logs, limits, health, certbot). (R4.1 to R4.3) | 1 h | Done |
| 7 | Operations scripts and guide in `deploy/hosted/`: bootstrap, secrets, up, renew timer, backup and restore, update and rollback, owner tunnel CLI, teardown. (R4.4, R4.5) | 0.75 h | Done |
| 8 | Local rehearsal in a fresh `warden-hosted` project (self-signed certificate standing in for Let's Encrypt): the full new test set, the raw-socket suite, the real-Chrome playground walkthrough, two-browser busy check, existing regression suites. (R5) | 1 h | Done |
| 9 | **After explicit authorization:** create the Lightsail instance (us-west-2, 4 GB), static IP, firewall, DNS, Let's Encrypt; deploy; public verification (raw-socket suite with TLS verification, external port scan, cookie, Origin and CSRF checks, browser walkthrough, restart drill, backup and restore drill). (R4, R5) | 1.5 h |  |
| 10 | Documentation: README hosted section, `SECURITY.md` hosted assumptions and limitations, `docs/kiro-usage.md`, submission checklist (URL and access-code instructions). | 0.5 h |  |

Task 3 as built: the slot lock is the `demo_control` row (with `uq_demo_sessions_live`), and the owner CLI commands are `demo-init`, `demo-set-code`, `demo-status` and `demo-force-end`. Tests: `backend/tests/integration/test_demo_sessions.py` (22) and `demo/merchant_hub/tests/test_demo_fixtures.py`.

Tasks 4 and 5 as built (checkpoint 2):
- Runner `app/demo/runner.py`: 12 fixed steps (`scout_inventory` … `use_revoked`). Agent calls go through Warden's own ASGI app in process (`httpx.ASGITransport`) rather than over TCP to 127.0.0.1:8000: the same middleware, gateway and agent APIs, with no port or network dependency. Progress persisted per step in `demo_sessions.steps`; per-session lock; shielded execution; stable `Idempotency-Key` `demo-<session>-<step>`; unknown outcomes recorded, never retried; strict order. The guided-demo constants are mirrored, not shared through an extracted module (the script runs outside the backend image).
- Evidence `app/demo/evidence.py`: ownership derived from the session's credentials and its fixture customers' delegations, never from organization alone. Inspector builder factored out of `gateway/router_admin.py` (`request_detail`).
- Routes: `POST /api/v1/demo/steps/{step}`, `POST /api/v1/demo/approvals/{id}/{approve|reject}`, `GET /api/v1/demo/{requests,requests/{id},approvals/{id},delegation,audit}`. `GET /api/v1/demo/session` does not count as activity.
- Limits: `DEMO_MAX_SESSIONS_PER_HOUR` (12) and `DEMO_MAX_SESSIONS_PER_DAY` (100), checked under the acquisition lock (429 `demo_capacity_reached`).
- Frontend `/playground` (`frontend/src/features/playground/`), reusing `InspectorBody`. The customer page fix was not needed: the hosted demo uses the `merchanthub-demo` organization the page already targets; customer-page revocation still works.
- Local isolated project: `demo/playground.sh` (`warden-playground`, https://127.0.0.1:29443/playground). Browser walkthrough: `demo/browser/playground.mjs` (19 checks). Tests: `backend/tests/integration/test_demo_playground.py` (16).

Tasks 6 to 8 as built (checkpoint 3):
- `docker-compose.hosted.yml` (project `warden-hosted`): nginx publishes 80 and 443, plus the owner listener on host loopback 8443. The database, MerchantHub and backend sit on an `internal` network (no ports, no egress). `uvicorn --workers 1` plus a PostgreSQL advisory lock that makes a second demonstration process fail at startup. Restart policies, health checks, `json-file` 10 MB × 5, memory limits (db 768m, backend 512m, hub 384m, web 128m), `no-new-privileges`.
- `frontend/deploy/hosted/`: the public server is an explicit route allowlist (listed at the top of the template) with exact Host and SNI, raw-target and query refusal, per-route methods, rate limits (access-code attempts 5/min, visitor API 300/min, customer sign-in 10/min, general 20 r/s, 20 connections), a 16 KiB body cap, fixed JSON errors and full security headers. Owner sign-in is not "loopback-only on 443" as first designed: it is a separate listener on port 8443, bound to the host's loopback and reached through an SSH tunnel.
- `deploy/hosted/`: `hosted.sh` (secrets, up, cert-init/--dry-run, cert-renew, set-code, status, force-end, logs, backup, restore, update, rollback, install-timers, verify, secret-scan, teardown; destructive commands ask for the project name), `bootstrap.sh`, `placeholder_cert.py`, `verify_ingress.py` (151 checks), `secret_scan.sh`, `RUNBOOK.md`.
- Rehearsal: the same files as project `warden-hosted-rehearsal` (`WARDEN_HOSTED_REHEARSAL=1`), loopback ports 18080/18443/18444, test domain `warden.test` with a local CA. Not rehearsable: Let's Encrypt for a real domain, public DNS, the Lightsail firewall.
- Fixed during the rehearsal: Host mismatch after a valid SNI returned 404 instead of closing; `/favicon.ico` 404; `/availability` advertised a slot that capacity limits would refuse; a delegation approved by a different customer account was accepted and not cleaned up (now revoked immediately, and cleanup covers every delegation started by the session's bootstrap credential).

- Pre-deployment security review: consent identity binding (`app/demo/consent_guard.py`). A consent request started by a demonstration session's bootstrap credential accepts only that session's fictional customer, checked at customer sign-in, at the decision, and at code pickup and exchange (refusals roll back). It applies only with the demonstration enabled and only to those consent requests. The runner check and cleanup remain as defense in depth. `verify_ingress.py` also checks the previous session's IDs through the ingress; `hosted.sh` gained `restart`, `close-public`, `open-public` and `cert-renew --dry-run`.

Total: 14.5 h at full estimate. Expected about 12 h, because tasks 3 to 5 reuse the guided-demo logic, the inspector builder and the existing services.

## Fallback if the interactive playground cannot be completed in time
**F1. Hosted read-only evidence of a real run** (tasks 1, 6, 7 and 9, plus a reduced 4 and 5; about 6 to 7.5 h):
- the owner runs the guided demonstration once on the server, through the SSH tunnel;
- a public, unauthenticated `GET /api/v1/demo/showcase` returns the inspector views of that run's fixed request IDs, through the same session-scoped builder;
- a read-only `/playground` shows them.

This is a functional hosted URL with real recorded decisions and no visitor mutations. Without the interactive session there is no access code, slot or cleanup.

**F2. No hosted URL:** submit with local installation (`demo/setup-env.sh`, `demo/stack.sh up`, `demo/stack.sh demo`) and the video. This is acceptable only if the rules allow test-build access instead of a hosted URL.

## Coverage map
| Criterion | Tasks |
|---|---|
| R0 | design §0 (done) |
| R1 | 1 |
| R2 | 2, 3 |
| R3 | 4, 5 |
| R4 | 6, 7, 9 |
| R5 | 3, 4, 8, 9 |
