# Technical highlights

- **Composed authority, deterministic evaluation.** Effective authority is the intersection of organization policy, agent state, current customer entitlements, delegation and task. A pure evaluator (no I/O) returns ALLOW, DENY or REVIEW. Deny overrides, and review requires an explicit allow. Evaluation errors and missing context deny. The evaluator has 8 Hypothesis properties, and a mutation check was detected by 14 tests.
- **Raw-path-first gateway.**
  - The path is validated before decoding, only registered templates are allowed, and the upstream path is rendered from validated parameters.
  - Only one upstream origin is allowed, with no redirects, no proxy inheritance and constructed headers.
  - Both frontend servers refuse ambiguous paths before proxying and never serve the gateway, verified with raw-socket tests (dev 40, production 47).
- **Consent with verified identity.** The upstream signs a 60-second Ed25519 JWT assertion, and Warden verifies it with only the public key and a pinned algorithm. The assertion has a one-time `jti` and is bound to the consent session. The single-use code is bound to the initiating credential.
- **Atomic budgets with honest outcomes.**
  - Delegation and task rows are locked in PostgreSQL before dispatch, and the reservation and dispatch intent are persisted together.
  - Settlement is one of consumed, released (confirmed no effect) or unknown (retained, never retried).
  - Idempotency scopes give stable upstream keys and stay compatible with pre-upgrade records.
- **Human approval without a blank cheque.** The exact validated request is stored under a binding hash, and approval re-runs the full pipeline from it. Claims are serialized, so execution happens at most once, as a separate execution record. Tampering, expiry, revocation, policy changes and budget exhaustion all prevent execution.
- **Explainable decisions.** A bounded per-request trace across 12 authorization stages, recorded only where the pipeline reached them. The inspector distinguishes passed, failed, review, pending, not applicable, not reached and unknown.
- **Separation of duties in deployment.** The runtime roles are not superusers, and only on-demand tools get admin database credentials. The long-running services never see demo customer passwords.
- **Production-mode evaluation.** The production project runs `APP_ENV=production` with `Secure` `__Host-` cookies, HTTPS admin origins and CSP behind nginx with TLS. It is reproducible from empty volumes with `demo/stack.sh up`.
- **Real LLM agent outside the trust boundary.** A standard-library tool-calling loop works with any OpenAI-compatible endpoint (local Ollama by default). Six fixed tools all call Warden's gateway. Credentials are held by the executor and never reach the model (tested). The loop is bounded, mutations are never retried, and arguments are validated locally.
