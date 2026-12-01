"""Plays the customer for automated runs: signs in through the production frontend and approves one consent
request (the same API the consent page uses). Interactive demonstrations use the browser instead.
Usage: python /demo/customer_consent.py <consent-url-or-id>   (CUSTOMER_USERNAME, CUSTOMER_PASSWORD, WEB_URL)"""
import os
import sys
from guided_demo import Http, WEB


def main() -> int:
    consent_id = sys.argv[1].rstrip("/").rsplit("/", 1)[-1]
    customer = Http(WEB, True)
    s, login, _ = customer.call("POST", "/api/v1/customer/login", {"consent_session_id": consent_id, "username": os.environ["CUSTOMER_USERNAME"],
                                                                   "password": os.environ["CUSTOMER_PASSWORD"]})
    if s != 200:
        print(f"customer sign-in failed ({s})")
        return 1
    customer.csrf = login["csrf_token"]
    _, view, _ = customer.call("GET", f"/api/v1/customer/consents/{consent_id}")
    print(f"customer reviews: {view['agent']['name']} requests {', '.join(view['operations'])}")
    s, body, _ = customer.call("POST", f"/api/v1/customer/consents/{consent_id}/approve", {"scope_hash": view["scope_hash"]})
    print(f"customer decision: {s} {(body or {}).get('status')}")
    return 0 if s == 200 else 1


if __name__ == "__main__":
    sys.exit(main())
