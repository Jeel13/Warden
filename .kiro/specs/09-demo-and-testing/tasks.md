# Tasks: Demo, deployment and submission
Implement one task at a time, run its tests and mark it done only after verification. Use Python for edits. Revised estimate: 8 to 10 hours.

- [x] 1. Pre-implementation verification (R0.1), the legacy idempotency scope fix with a regression test (R0.2), and tracking `.kiro` (R0.3). Regression.
- [x] 2. Move the demo customer passwords to `merchant-hub-provision`, and update the setup steps and scripts. (R2.3)
- [x] 3. Production frontend: `Dockerfile.web`, `nginx.conf`, TLS provisioning, and a demo Compose override with `demo/stack.sh`. Fresh install in `warden-demo`. (R1.1 to R1.7, R2.1, R2.2, R2.4, R2.6, R6)
- [x] 4. Frontend-origin tests against the production and dev servers. (R1.8)
- [x] 5. LLM agent: provider, executor, session, loop and CLI, plus the Ollama service. Mocked-provider integration tests and unit tests. (R3, R4)
- [x] 6. Live model run with a local model, reported truthfully. (R3.9)
- [x] 7. Guided demonstration script and guide, run against `warden-demo`. (R5, R6)
- [x] 8. Browser verification against the production serving configuration. (R9.1)
- [x] 9. Documentation: README, `docs/architecture.md`, `SECURITY.md`, `docs/kiro-usage.md`, `docs/submission/*`, and the environment variable reference. (R2.5, R7)
- [x] 10. Repository cleanup review and final verification with before/after evidence on the development data. (R8, R9)

## Coverage map
| Criterion | Tasks |
|---|---|
| R0 | 1 |
| R1.1 to R1.7 | 3 |
| R1.8 | 4 |
| R2.1, R2.2, R2.4, R2.6 | 3 |
| R2.3 | 2 |
| R2.5 | 9 |
| R3.1 to R3.8, R4 | 5 |
| R3.9 | 5, 6 |
| R5 | 7 |
| R6 | 3, 7 |
| R7 | 9 |
| R8, R9 | 8, 10 |
