#!/usr/bin/env python3
"""End-to-end test against a DEPLOYED environment (run by the pipeline after every dev deploy).

It creates a throwaway Cognito user with a random password (nothing is stored anywhere), signs in
through the test app client, drives real orders through the real saga, and deletes the user.

    python scripts/e2e.py --region <r> --api-url <url> --user-pool-id <id> --client-id <test client id>

Needs AWS credentials allowed to administer the user pool (the dev deploy role is).
What it proves: auth is enforced, an approved order is CONFIRMED, replaying an Idempotency-Key does
not duplicate the order, a declined card FAILS the order and gives the stock back, a flaky provider
is retried to success, and an oversized order is rejected for stock.
"""

import argparse
import json
import secrets
import string
import sys
import time
import urllib.error
import urllib.request
import uuid

import boto3

POLL_SECONDS = 90


def http(method, url, token=None, body=None, headers=None):
    request = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None)
    request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"{}")


def random_password() -> str:
    alphabet = string.ascii_letters + string.digits
    return "Aa1!" + "".join(secrets.choice(alphabet) for _ in range(20))


def wait_until(description, condition, seconds=POLL_SECONDS, interval=2):
    deadline = time.time() + seconds
    while time.time() < deadline:
        result = condition()
        if result:
            return result
        time.sleep(interval)
    raise AssertionError(f"timed out after {seconds}s waiting for: {description}")


class Checks:
    def __init__(self):
        self.failures = []

    def check(self, name, condition, detail=""):
        print(f"{'PASS' if condition else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not condition else ""))
        if not condition:
            self.failures.append(name)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--region", required=True)
    parser.add_argument("--api-url", required=True)
    parser.add_argument("--user-pool-id", required=True)
    parser.add_argument("--client-id", required=True, help="the TEST app client (enable_test_client = true)")
    args = parser.parse_args()
    api = args.api_url.rstrip("/")

    cognito = boto3.client("cognito-idp", region_name=args.region)
    username = f"e2e-{uuid.uuid4().hex[:12]}@example.com"
    password = random_password()
    checks = Checks()

    cognito.admin_create_user(
        UserPoolId=args.user_pool_id, Username=username, MessageAction="SUPPRESS",
        UserAttributes=[{"Name": "email", "Value": username}, {"Name": "email_verified", "Value": "true"}],
    )
    try:
        cognito.admin_set_user_password(
            UserPoolId=args.user_pool_id, Username=username, Password=password, Permanent=True
        )
        token = cognito.initiate_auth(
            ClientId=args.client_id,
            AuthFlow="USER_PASSWORD_AUTH",
            AuthParameters={"USERNAME": username, "PASSWORD": password},
        )["AuthenticationResult"]["IdToken"]

        def place(items, payment="tok_visa", key=None):
            key = key or f"e2e-{uuid.uuid4().hex}"
            return http("POST", f"{api}/orders", token, {"items": items, "paymentToken": payment}, {"Idempotency-Key": key})

        def settle(order_id):
            def done():
                _, order = http("GET", f"{api}/orders/{order_id}", token)
                return order if order.get("status") != "PENDING" else None
            return wait_until(f"order {order_id[:8]} to leave PENDING", done)

        def stock(sku):
            _, body = http("GET", f"{api}/products", token)
            return next(p["available"] for p in body["products"] if p["sku"] == sku)

        # 1. security basics
        status, body = http("GET", f"{api}/health")
        checks.check("health endpoint is public", status == 200 and body.get("status") == "ok")
        status, _ = http("GET", f"{api}/orders")
        checks.check("orders require a token (401 without one)", status == 401)

        # 2. happy path through the whole saga
        before = stock("widget")
        status, order = place([{"sku": "widget", "qty": 2}])
        checks.check("order is accepted as PENDING", status == 201 and order["status"] == "PENDING", str(order))
        final = settle(order["orderId"])
        checks.check("approved order is CONFIRMED", final["status"] == "CONFIRMED", str(final))
        wait_until("stock to drop by 2", lambda: stock("widget") == before - 2)
        checks.check("stock was reduced by the order", True)

        # 3. idempotency
        key = f"e2e-idem-{uuid.uuid4().hex}"
        _, first = place([{"sku": "widget", "qty": 1}], key=key)
        _, second = place([{"sku": "widget", "qty": 1}], key=key)
        checks.check("replaying an Idempotency-Key returns the same order", first["orderId"] == second["orderId"])
        settle(first["orderId"])

        # 4. declined card: order fails and stock comes back (compensation)
        before = stock("gizmo")
        _, declined = place([{"sku": "gizmo", "qty": 3}], payment="tok_decline")
        final = settle(declined["orderId"])
        checks.check("declined card FAILS the order", final["status"] == "FAILED", str(final))
        checks.check("failure reason is explained", final.get("failureReason") == "Payment declined", str(final))
        wait_until("stock to be released", lambda: stock("gizmo") == before)
        checks.check("stock was released after the decline (compensation)", True)

        # 5. transient provider failure is retried by Step Functions
        _, flaky = place([{"sku": "widget", "qty": 1}], payment="tok_flaky")
        final = settle(flaky["orderId"])
        checks.check("flaky provider is retried and the order is CONFIRMED", final["status"] == "CONFIRMED", str(final))

        # 6. not enough stock
        _, oversized = place([{"sku": "gadget", "qty": 99}])
        final = settle(oversized["orderId"])
        checks.check("oversized order FAILS for stock", final["status"] == "FAILED", str(final))
        checks.check("reason says insufficient stock", final.get("failureReason") == "Insufficient stock", str(final))

        # 7. validation
        status, _ = http("POST", f"{api}/orders", token, {"items": []}, {"Idempotency-Key": f"e2e-{uuid.uuid4().hex}"})
        checks.check("invalid order is rejected with 400", status == 400)
    finally:
        cognito.admin_delete_user(UserPoolId=args.user_pool_id, Username=username)

    print()
    if checks.failures:
        print(f"{len(checks.failures)} check(s) failed: {', '.join(checks.failures)}")
        return 1
    print("all end-to-end checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
