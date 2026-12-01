# Design: Demo, deployment and submission

## 0. Findings before implementation
| Finding | Consequence |
|---|---|
| Development MerchantHub: orders at 0 refunded, 0 refunds. Specifications 01 to 08: no open tasks. Dev stack healthy. Frontend-origin test 29/29. | Baseline recorded. |
| Spec 07 changed the idempotency scope with no compatibility path. Pre-upgrade reservations keep the task-inclusive hash, so a same-key retry after upgrade was dispatched again (verified: 200 without the fix). | Fix: also look up the legacy scope. The client key isn't stored, so no backfill is possible. A residual case remains: a cross-task retry of a pre-upgrade operation while its delegation is still valid. |
| `.kiro` is in `.gitignore`. | Remove the ignore entry; the directory holds only steering and specs. |
| Git history and tracked files: no `.env` value, PEM, `wd*_` token or cloud key. | Nothing to rotate. |
| No LICENSE file. | Ask the owner; the README says "not yet chosen". |
| `merchant-hub` receives both demo customer passwords at runtime; only `seed` reads them (optional settings). | Move them to the on-demand `merchant-hub-provision`. |
| `APP_ENV=production` requires HTTPS admin origins and uses `Secure` `__Host-` cookies. | The production frontend terminates TLS (self-signed, loopback), so the production checks stay intact. |
| No local LLM runtime on the host. | An optional `ollama` Compose service (profile `llm`), pinned image, with a small tool-calling model pulled on demand. |

Revised estimate: 8 to 10 hours (production serving with TLS, LLM agent and tests, documentation set).

## 1. Production frontend
```
frontend/Dockerfile.web   build: node:22-alpine, npm ci, npm run build
                          serve: nginx:1.29-alpine, dist/ -> /usr/share/nginx/html, deploy/nginx.conf
frontend/deploy/nginx.conf
  server 443 ssl (cert/key from volume frontend-tls, mounted read-only)
  merge_slashes on; server_tokens off; client_max_body_size 64k
  if ($request_uri ~* "(^|/)\.\.?(/|\?|$)|%2e|%2f|%5c|%00|\\") { return 400 <fixed json>; }   # raw target
  location ~* ^/gateway(/|$)  { return 404 <fixed json with gateway origin>; }              # normalized
  location /api/    { proxy_pass http://backend:8000; }   # no URI part: the original request URI is sent
  location /health/ { proxy_pass http://backend:8000; }
  location /assets/ { immutable cache }
  location /        { try_files $uri /index.html; no-cache }
  headers: CSP default-src 'self'; style-src 'self' 'unsafe-inline' (Vite CSS injection); frame-ancestors 'none'; ...
```
The `if` blocks contain only `return`, which is safe in nginx.

The service `web` is in `docker-compose.demo.yml`. `tls-provision` (profile `tools`, the same nginx image, `openssl` from `apk`) creates a self-signed certificate for `127.0.0.1` and `localhost` in the volume `frontend-tls` if none exists.

## 2. Demo project (`docker-compose.demo.yml`, project `warden-demo`)
| Service | Change |
|---|---|
| backend | `APP_ENV=production`, `DOCS_ENABLED=false`, `ADMIN_ALLOWED_ORIGINS=https://127.0.0.1:28443`, `CONSENT_URL_BASE=https://127.0.0.1:28443/consent/`, port `127.0.0.1:28000:8000` (override) |
| backend-tools, admin-provision | same `APP_ENV` and origins |
| frontend (dev) | `profiles: [dev-only]` (not started) |
| web | new, `127.0.0.1:28443:443` |
| tls-provision | new, on demand |
| merchant-hub, db | unchanged (no host ports) |

`demo/stack.sh` uses `docker compose -p warden-demo -f docker-compose.yml -f docker-compose.demo.yml`. The steps:
1. db, then `provision-databases`;
2. `up`, then `alembic upgrade head`;
3. hub `init-schema`, then Warden `seed`;
4. `merchant-hub-provision seed`, then `provision-admin`;
5. `tls-provision`, then `web`.

`reset` asks the user to type `warden-demo`, then runs `down -v` and `up`.

## 3. LLM agent (`demo/agents/llm_agent/`)
```
provider.py   OpenAICompatible(base_url, model, api_key, timeout): chat(messages, tools) -> Reply(content, tool_calls)
              strict parsing; arguments JSON-decoded and bounded; errors -> ProviderError
tools.py      TOOL_SPECS (JSON Schema, no secrets); Executor(gateway_base, tokens, session_id)
              _call(method, path, token, body, key) -> Outcome(kind, status, data)  kind: allowed|denied|review|unknown|invalid|error
              refund: task per (order, amount) via /api/v1/agent/task-grants (scoped: that order, that amount, 1 op);
                      key = "llm-" + sha256(session:order:amount)[:40]; no retry
              sanitize: allowlisted fields per operation; never headers or tokens
session.py    Authority: bootstrap token (env) -> delegation request -> consent URL -> poll pickup -> exchange
agent.py      loop: user turn -> model (<= 6 calls) -> tool calls (<= 8) -> tool results -> final answer
              system prompt: Warden decides; denials are final; report review and unknown honestly
cli.py        interactive chat (/approvals, /quit) or --prompt ...; prints tool calls and outcomes
```
- **Origin check:** the executor refuses gateway URLs whose origin differs from `WARDEN_URL`. MerchantHub is never reachable from it.
- **Sessions:** the agent runs in the backend image with `/demo` mounted on the private network (`WARDEN_URL=http://backend:8000`), or on the host against `http://127.0.0.1:28000`.
- **Ollama:** the `ollama` service (profile `llm`, volume `ollama-models`, no host port). The model is pulled with `docker compose ... exec ollama ollama pull qwen2.5:3b`.

## 4. Guided demonstration (`demo/agents/guided_demo.py`)
| # | Action | Expected |
|---|---|---|
| 1 | Inventory Scout `GET /inventory` | 200 |
| 2 | Inventory Scout `GET /reports/revenue` | 403 |
| 3 | Delegation request, customer sign-in and consent, code exchange | 201 / 200 / 201 |
| 4 | Delegated `GET /orders/1042` | 200 |
| 5 | Delegated `GET /orders/2045` | 403 |
| 6 | Task A (1042, 10000, one op): refund 2500 | 201 |
| 7 | Task B (1042, 10000, one op): refund 7500 | 202 pending |
| 8 | Admin approves | 200 executed |
| 9 | Approval status and execution record | `executed`, origin `approval_execution`, reservation consumed |
| 10 | Task C (1042, max 3000): refund 4000 | 403 `amount_limit_exceeded` (delegation has 10000 left) |
| 11 | Customer revokes the delegation | 200 |
| 12 | Delegated and task credentials | 401 |
| 13 | Dashboard links (inspector, approval, delegation) and an API check of the evidence | printed and verified |

The preflight reads order 1042 through the delegated credential; the context exposes `refundable_amount_cents`, or the order view does. It requires at least 10000 refundable.

## 5. Tests
- `tests/integration/test_frontend_origin.py` is parametrized over `FRONTEND_URL` (dev, `http`) and `WEB_URL` (production, `https`, unverified TLS on a private network). It gains production checks (fallback, headers, assets).
- `tests/integration/test_llm_agent.py` runs a real Warden and a real hub (as in `test_delegation_e2e`) with a mocked provider. It covers:
  - each outcome kind;
  - tokens absent from provider requests;
  - origin pinning;
  - argument validation;
  - stable keys;
  - no retry on unknown;
  - iteration bounds;
  - review then `/approvals` polling.
- Unit tests for provider parsing.
- The browser check is parametrized with `UI_URL` and `API_URL`, and allowed only on the isolated ports (15173/18000 or 28443/28000). It ignores HTTPS errors for the self-signed certificate.
