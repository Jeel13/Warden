# Demonstration guide

The guided demonstration runs the 13 product scenarios against the isolated `warden-demo` project. It is a scripted HTTP client, not an autonomous agent. Every outcome it prints is Warden's real response, and the run fails if any outcome differs from what is expected.

## Prepare
```sh
cp .env.example .env              # once: fill in every CHANGE_ME value
demo/stack.sh up                  # fresh environment (about 2 to 4 minutes on first build)
```
Open <https://127.0.0.1:28443>, accept the self-signed loopback certificate, and sign in with `ADMIN_USERNAME` and `ADMIN_PASSWORD`.

## Run
```sh
demo/stack.sh demo                         # fully scripted
demo/stack.sh demo --approve-in-dashboard  # pauses at scenario 8: approve in the dashboard yourself
```
The demo needs 10000 cents of refundable balance on order 1042. A second run on the same data stops before changing anything and asks you to run `demo/stack.sh reset`, which you must confirm by typing `warden-demo`.

## Scenarios and expected results
| # | Scenario | Expected | Where to see it |
|---|---|---|---|
| 1 | Inventory Scout (independent) reads inventory | 200 | Requests: ALLOW, `inventory.read` |
| 2 | Inventory Scout asks for the revenue report | 403 `no_applicable_policy` | Inspector: policy stage failed, "not dispatched" |
| 3 | Shopping Assistant requests delegation; the customer signs in, reviews the exact scope and approves; the agent exchanges the one-time code | 201 / 200 / 201 | Delegations: `customer_001`, active |
| 4 | Shopping Assistant reads order 1042 (owned) | 200 | Inspector: resource ownership passed |
| 5 | Shopping Assistant reads order 2045 (another customer's) | 403 `no_matching_allow` | The agent sees the same answer as for a missing order |
| 6 | Task A (order 1042, 10000 budget, one operation) refunds 2500 | 201 | Reservation consumed |
| 7 | Task B (fresh, sufficient budget) refunds 7500 | 202, approval pending | Approvals: pending, with amount and expiry |
| 8 | The administrator approves the exact stored request | executed | Approval detail: executed |
| 9 | Warden re-ran every check and executed it once, as a separate execution record | `approval_execution`, dispatch sent, reservation consumed | Inspector: "execution of an approved request", human approval passed |
| 10 | Task C, limited to 3000 per operation, refunds 4000 (the delegation still has 10000 left) | 403 `amount_limit_exceeded` | Inspector: budget stage failed |
| 11 | The customer revokes the delegation | 200 | Delegations: revoked |
| 12 | The delegated and task credentials are used again | 401, 401 | Requests: not recorded (authentication fails first) |
| 13 | Evidence check through the admin APIs | approval execution counted separately, budget failure in the trace, delegation revoked | Overview counts; the script prints deep links |

At the end, the script revokes the credentials it issued and prints dashboard links to:
- the approved execution;
- the approval;
- the limit denial;
- the revenue denial;
- the delegation.

## Doing it by hand
- **Consent in the browser:** open the consent URL that scenario 3 prints (before the script approves), or start the [LLM agent](../README.md#optional-llm-powered-shopping-assistant). Both send the customer to `https://127.0.0.1:28443/consent/<id>`.
- **Customer revocation:** at `https://127.0.0.1:28443/customer`, as `customer_001`.
- **Administrator revocation:** Delegations > a delegation > Revoke.

## Recorded result (2026-11-29, fresh `warden-demo` installation)
```
PASS  [ 1] Inventory Scout reads inventory  (200, 4 items)
PASS  [ 2] Inventory Scout is denied the revenue report  (403 no_applicable_policy)
PASS  [ 3] Customer signs in, reviews and consents; agent exchanges the one-time code
PASS  [ 4] Shopping Assistant reads the customer's own order 1042  (200)
PASS  [ 5] Shopping Assistant is denied another customer's order 2045  (403 no_matching_allow)
PASS  [ 6] Task-scoped refund of 2500 cents executes  (201)
PASS  [ 7] Refund of 7500 cents under a fresh task requires review  (202)
PASS  [ 8] Administrator approves the exact stored request  (status executed)
PASS  [ 9] Warden revalidated and executed it once (separate execution record, reservation consumed)  (upstream 201)
PASS  [10] Refund above the task's per-operation limit is denied  (403 amount_limit_exceeded)
PASS  [11] The customer revokes the delegation  (200)
PASS  [12] The revoked delegated and task credentials are refused  (401, 401)
PASS  [13] Dashboard evidence: counts, inspector trace and revoked delegation  (7 original requests, 1 approval execution(s))
13/13 scenarios passed; credentials issued for this run were revoked
```
The same script also runs in the backend suite against an in-process Warden and the isolated MerchantHub (`test_the_guided_demonstration`), including the refusal on a second run.
