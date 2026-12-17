"""Data access for the single DynamoDB table.

Item layout (all in one table, see docs/adr/0002):

    Order        PK=ORDER#<id>  SK=META          status, items, total, userId, ...
                 GSI1PK=USER#<userId>  GSI1SK=ORDER#<createdAt>#<id>   (list a user's orders)
    Stock        PK=SKU#<sku>   SK=STOCK         available, price (cents), name
    Reservation  PK=ORDER#<id>  SK=RESERVATION   marker proving stock was taken (idempotency)
    Payment      PK=ORDER#<id>  SK=PAYMENT       marker proving the charge happened (idempotency)

Money is always an integer number of cents.
"""

import base64
import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal

from boto3.dynamodb.conditions import Key
from boto3.dynamodb.types import TypeSerializer
from botocore.exceptions import ClientError

from . import aws, config
from .errors import (
    InsufficientStock,
    InvalidTransition,
    OrderNotFound,
    TransientInventoryError,
    ValidationError,
)

_serializer = TypeSerializer()

GSI1 = "GSI1"


# --------------------------------------------------------------------------- helpers
def _ser(item: dict) -> dict:
    """Python values -> DynamoDB typed values (needed by the low-level transaction API)."""
    return {key: _serializer.serialize(value) for key, value in item.items()}


def to_native(value):
    """DynamoDB returns numbers as Decimal; convert to int/float so they are JSON serialisable."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {key: to_native(val) for key, val in value.items()}
    if isinstance(value, list):
        return [to_native(val) for val in value]
    return value


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _table():
    return aws.dynamodb_resource().Table(config.table_name())


def _error_code(error: ClientError) -> str:
    return error.response.get("Error", {}).get("Code", "")


def public_order(item: dict) -> dict:
    """The shape returned to API clients: never exposes the payment token or internal keys."""
    order = {
        "orderId": item["orderId"],
        "status": item["status"],
        "total": item["total"],
        "items": [
            {"sku": line["sku"], "qty": line["qty"], "unitPrice": line["unitPrice"]}
            for line in item["items"]
        ],
        "createdAt": item["createdAt"],
        "updatedAt": item["updatedAt"],
    }
    if item.get("failureReason"):
        order["failureReason"] = item["failureReason"]
    return order


# --------------------------------------------------------------------------- stock
def get_stock(skus: list[str]) -> dict[str, dict]:
    """Return {sku: stock item} for the SKUs that exist."""
    if not skus:
        return {}
    name = config.table_name()
    request = {name: {"Keys": [{"PK": f"SKU#{sku}", "SK": "STOCK"} for sku in skus]}}
    found: dict[str, dict] = {}
    while request:
        response = aws.dynamodb_resource().batch_get_item(RequestItems=request)
        for item in response["Responses"].get(name, []):
            found[item["PK"].removeprefix("SKU#")] = to_native(item)
        request = response.get("UnprocessedKeys") or {}
    return found


def put_stock(sku: str, name: str, price_cents: int, available: int) -> None:
    _table().put_item(
        Item={
            "PK": f"SKU#{sku}",
            "SK": "STOCK",
            "entity": "STOCK",
            "sku": sku,
            "name": name,
            "price": price_cents,
            "available": available,
            # Every product also lives in the "CATALOG" partition of GSI1, so listing the catalog
            # is a cheap Query instead of a table Scan.
            "GSI1PK": "CATALOG",
            "GSI1SK": f"SKU#{sku}",
        }
    )


def list_products() -> list[dict]:
    response = _table().query(IndexName=GSI1, KeyConditionExpression=Key("GSI1PK").eq("CATALOG"))
    return [
        {
            "sku": item["sku"],
            "name": item["name"],
            "price": item["price"],
            "available": item["available"],
        }
        for item in to_native(response.get("Items", []))
    ]


# --------------------------------------------------------------------------- orders
def create_order(user_id: str, lines: list[dict], payment_token: str) -> dict:
    """Insert a PENDING order. `lines` are [{sku, qty, unitPrice}] with prices looked up server-side."""
    order_id = str(uuid.uuid4())
    created = now_iso()
    item = {
        "PK": f"ORDER#{order_id}",
        "SK": "META",
        "entity": "ORDER",
        "orderId": order_id,
        "userId": user_id,
        "status": "PENDING",
        "items": lines,
        "total": sum(line["unitPrice"] * line["qty"] for line in lines),
        "paymentToken": payment_token,  # simulated; a real system would hold a provider reference
        "createdAt": created,
        "updatedAt": created,
        "GSI1PK": f"USER#{user_id}",
        "GSI1SK": f"ORDER#{created}#{order_id}",
    }
    _table().put_item(Item=item, ConditionExpression="attribute_not_exists(PK)")
    return item


def get_order_item(order_id: str) -> dict | None:
    """The full internal item (includes the payment token). Only saga code should use this."""
    response = _table().get_item(Key={"PK": f"ORDER#{order_id}", "SK": "META"}, ConsistentRead=True)
    item = response.get("Item")
    return to_native(item) if item else None


def list_orders(user_id: str, limit: int = 25, next_token: str | None = None) -> tuple[list, str | None]:
    query = {
        "IndexName": GSI1,
        "KeyConditionExpression": Key("GSI1PK").eq(f"USER#{user_id}"),
        "ScanIndexForward": False,  # newest first
        "Limit": limit,
    }
    if next_token:
        query["ExclusiveStartKey"] = _decode_token(next_token, user_id)
    response = _table().query(**query)
    orders = [public_order(to_native(item)) for item in response.get("Items", [])]
    last_key = response.get("LastEvaluatedKey")
    return orders, _encode_token(last_key) if last_key else None


def _encode_token(key: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(key).encode()).decode()


def _decode_token(token: str, user_id: str) -> dict:
    try:
        key = json.loads(base64.urlsafe_b64decode(token.encode()))
    except (ValueError, json.JSONDecodeError) as error:
        raise ValidationError("nextToken is not valid") from error
    # A tampered token must never let a caller page through someone else's orders
    if not isinstance(key, dict) or key.get("GSI1PK") != f"USER#{user_id}":
        raise ValidationError("nextToken is not valid")
    return key


def set_order_status(order_id: str, status: str, reason: str | None = None) -> dict:
    """Move an order out of PENDING. Safe to call twice with the same target (idempotent)."""
    expression = "SET #s = :new, updatedAt = :now"
    values = {":new": status, ":pending": "PENDING", ":now": now_iso()}
    if reason:
        expression += ", failureReason = :reason"
        values[":reason"] = reason
    try:
        response = _table().update_item(
            Key={"PK": f"ORDER#{order_id}", "SK": "META"},
            UpdateExpression=expression,
            ConditionExpression="#s = :pending",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues=values,
            ReturnValues="ALL_NEW",
        )
        return to_native(response["Attributes"])
    except ClientError as error:
        if _error_code(error) != "ConditionalCheckFailedException":
            raise
    current = get_order_item(order_id)
    if current is None:
        raise OrderNotFound(order_id)
    if current["status"] == status:
        return current  # already there: a retried step, not an error
    raise InvalidTransition(f"order {order_id} is {current['status']}, cannot become {status}")


# --------------------------------------------------------------------------- inventory saga steps
def _cancellation_codes(error: ClientError) -> list[str]:
    return [reason.get("Code", "None") for reason in error.response.get("CancellationReasons", [])]


def reserve_inventory(order_id: str, lines: list[dict]) -> str:
    """Atomically take stock for every line, or take nothing.

    One transaction: a RESERVATION marker (fails if it already exists, which makes the step
    idempotent when Step Functions retries) plus a conditional decrement per SKU.
    Returns "RESERVED" or "ALREADY_RESERVED". Raises InsufficientStock if any SKU is short.
    """
    table = config.table_name()
    marker = {
        "PK": f"ORDER#{order_id}",
        "SK": "RESERVATION",
        "entity": "RESERVATION",
        "items": [{"sku": line["sku"], "qty": line["qty"]} for line in lines],
        "createdAt": now_iso(),
    }
    actions = [
        {
            "Put": {
                "TableName": table,
                "Item": _ser(marker),
                "ConditionExpression": "attribute_not_exists(PK)",
            }
        }
    ]
    for line in lines:
        actions.append(
            {
                "Update": {
                    "TableName": table,
                    "Key": _ser({"PK": f"SKU#{line['sku']}", "SK": "STOCK"}),
                    "UpdateExpression": "SET available = available - :q",
                    "ConditionExpression": "attribute_exists(PK) AND available >= :q",
                    "ExpressionAttributeValues": _ser({":q": line["qty"]}),
                }
            }
        )
    try:
        aws.dynamodb_client().transact_write_items(TransactItems=actions)
        return "RESERVED"
    except ClientError as error:
        if _error_code(error) != "TransactionCanceledException":
            raise
        codes = _cancellation_codes(error)
        if codes and codes[0] == "ConditionalCheckFailed":
            return "ALREADY_RESERVED"  # marker exists: an earlier attempt already succeeded
        if "ConditionalCheckFailed" in codes:
            raise InsufficientStock("not enough stock for at least one item") from error
        raise TransientInventoryError(f"inventory transaction cancelled: {codes}") from error


def release_inventory(order_id: str) -> str:
    """Compensation: give the reserved stock back. Safe to run any number of times."""
    table = config.table_name()
    response = _table().get_item(Key={"PK": f"ORDER#{order_id}", "SK": "RESERVATION"}, ConsistentRead=True)
    marker = response.get("Item")
    if not marker:
        return "NOTHING_TO_RELEASE"
    actions = [
        {
            "Delete": {
                "TableName": table,
                "Key": _ser({"PK": f"ORDER#{order_id}", "SK": "RESERVATION"}),
                "ConditionExpression": "attribute_exists(PK)",
            }
        }
    ]
    for line in to_native(marker["items"]):
        actions.append(
            {
                "Update": {
                    "TableName": table,
                    "Key": _ser({"PK": f"SKU#{line['sku']}", "SK": "STOCK"}),
                    "UpdateExpression": "SET available = available + :q",
                    "ExpressionAttributeValues": _ser({":q": line["qty"]}),
                }
            }
        )
    try:
        aws.dynamodb_client().transact_write_items(TransactItems=actions)
        return "RELEASED"
    except ClientError as error:
        if _error_code(error) != "TransactionCanceledException":
            raise
        if _cancellation_codes(error)[:1] == ["ConditionalCheckFailed"]:
            return "ALREADY_RELEASED"
        raise TransientInventoryError("release transaction cancelled") from error
