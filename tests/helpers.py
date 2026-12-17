"""Small builders shared by the tests."""

import json

from orderflow.common import store


def api_event(method, path, body=None, headers=None, user="user-1", query=None):
    """An API Gateway HTTP API (payload v2) event as the JWT authorizer would deliver it."""
    return {
        "version": "2.0",
        "routeKey": f"{method} {path}",
        "rawPath": path,
        "rawQueryString": "",
        "headers": {"content-type": "application/json", **(headers or {})},
        "queryStringParameters": query,
        "requestContext": {
            "accountId": "123456789012",
            "apiId": "api-id",
            "authorizer": {"jwt": {"claims": {"sub": user}, "scopes": None}},
            "domainName": "example.execute-api.us-east-1.amazonaws.com",
            "domainPrefix": "example",
            "http": {
                "method": method,
                "path": path,
                "protocol": "HTTP/1.1",
                "sourceIp": "203.0.113.10",
                "userAgent": "pytest",
            },
            "requestId": "request-id",
            "routeKey": f"{method} {path}",
            "stage": "$default",
            "time": "01/Jan/2026:00:00:00 +0000",
            "timeEpoch": 1767225600000,
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def body_of(response: dict):
    return json.loads(response["body"])


def available(sku: str) -> int:
    return int(store.get_stock([sku])[sku]["available"])


def new_order(user="user-1", lines=None, token="tok_visa") -> dict:
    """Insert a PENDING order directly (bypassing the API) and return the stored item."""
    lines = lines or [{"sku": "widget", "qty": 2, "unitPrice": 1000}]
    return store.create_order(user, lines, token)
