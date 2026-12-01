"""The agent's own authority, through Warden's existing delegation workflow (no shortcuts).

A bootstrap credential (issued by an administrator) requests a delegation. The customer reviews and approves it in
the browser at the consent URL. The agent then picks up the one-time code and exchanges it for a delegated
credential. Nothing here is visible to the model."""
import json
import time
import urllib.error
import urllib.request

SCOPE = {"service_slug": "merchanthub", "operations": ["products.read", "orders.read", "orders.tracking", "orders.refund"],
         "limits": {"budget_cents": 20000, "max_amount_cents": 20000}, "ttl_seconds": 3600}


class SessionError(Exception):
    pass


def _call(url: str, token: str, method: str = "GET", body: dict | None = None) -> tuple[int, dict]:
    headers = {"Authorization": f"Bearer {token}"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data, headers, method=method), timeout=15) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}


def request_delegation(warden_url: str, bootstrap: str) -> dict:
    status, body = _call(warden_url.rstrip("/") + "/api/v1/agent/delegation-requests", bootstrap, "POST", SCOPE)
    if status != 201:
        raise SessionError(f"delegation request failed ({status} {body.get('error', {}).get('code')})")
    return {"id": body["id"], "consent_url": body["consent_url"], "expires_at": body["expires_at"]}


def complete_delegation(warden_url: str, bootstrap: str, request_id: str, wait_seconds: float = 600, poll: float = 2.0,
                        sleep=time.sleep) -> dict:
    """Wait for the customer's decision, then exchange the one-time code. Returns the delegated credential."""
    base = warden_url.rstrip("/") + f"/api/v1/agent/delegation-requests/{request_id}"
    deadline = time.monotonic() + wait_seconds
    while True:
        status, body = _call(base, bootstrap)
        if status != 200:
            raise SessionError(f"delegation status failed ({status})")
        if body.get("status") in ("rejected", "expired"):
            raise SessionError(f"the customer's consent request is {body['status']}")
        code = body.get("authorization_code")
        if code:
            status, exchanged = _call(base + "/exchange", bootstrap, "POST", {"code": code})
            if status != 201:
                raise SessionError(f"code exchange failed ({status})")
            return {"token": exchanged["token"], "delegation_id": exchanged["delegation_id"]}
        if time.monotonic() > deadline:
            raise SessionError("timed out waiting for the customer's consent")
        sleep(poll)
