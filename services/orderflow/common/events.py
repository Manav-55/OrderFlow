"""Domain events published to the EventBridge bus.

Event contract (the `detail` object):
    orderId, userId, status, total (integer cents), items [{sku, qty}], failureReason (optional)
Payment tokens and other sensitive input are never put on the bus.
"""

import json

SOURCE = "orderflow.orders"

ORDER_PLACED = "OrderPlaced"
ORDER_CONFIRMED = "OrderConfirmed"
ORDER_FAILED = "OrderFailed"

DETAIL_TYPES = (ORDER_PLACED, ORDER_CONFIRMED, ORDER_FAILED)

_STATUS_TO_EVENT = {
    "CONFIRMED": ORDER_CONFIRMED,
    "FAILED": ORDER_FAILED,
}


def detail_from_order(order: dict) -> dict:
    """Build the public event detail from a (native, not DynamoDB-typed) order item."""
    detail = {
        "orderId": order["orderId"],
        "userId": order["userId"],
        "status": order["status"],
        "total": int(order["total"]),
        "items": [{"sku": line["sku"], "qty": int(line["qty"])} for line in order.get("items", [])],
    }
    if order.get("failureReason"):
        detail["failureReason"] = order["failureReason"]
    return detail


def classify_change(old: dict | None, new: dict | None) -> str | None:
    """Decide which event (if any) a change to an order item represents.

    - a brand new PENDING order            -> OrderPlaced
    - PENDING becomes CONFIRMED / FAILED   -> OrderConfirmed / OrderFailed
    - anything else (e.g. updatedAt only)  -> no event
    """
    if new is None or new.get("SK") != "META" or new.get("entity") != "ORDER":
        return None
    if old is None:
        return ORDER_PLACED if new.get("status") == "PENDING" else None
    if old.get("status") != new.get("status"):
        return _STATUS_TO_EVENT.get(new.get("status"))
    return None


def bus_entry(detail_type: str, detail: dict, bus_name: str) -> dict:
    return {
        "Source": SOURCE,
        "DetailType": detail_type,
        "Detail": json.dumps(detail),
        "EventBusName": bus_name,
    }
