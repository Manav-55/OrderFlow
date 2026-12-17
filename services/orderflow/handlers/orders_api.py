"""HTTP API: place and read orders.

    GET  /health            public, used by smoke tests
    GET  /products          the catalog with live stock levels
    POST /orders            requires Idempotency-Key header; returns 201 with the PENDING order
    GET  /orders            the caller's orders, newest first (?limit=&nextToken=)
    GET  /orders/{orderId}  one order (404 if it is not the caller's)

Authentication is done before this code runs: API Gateway validates the Cognito JWT, and the
caller's identity is the verified `sub` claim.
"""

import re
from functools import cache

from aws_lambda_powertools import Logger, Metrics
from aws_lambda_powertools.event_handler import APIGatewayHttpResolver
from aws_lambda_powertools.event_handler.exceptions import (
    BadRequestError,
    NotFoundError,
    ServiceError,
)
from aws_lambda_powertools.logging import correlation_paths
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.idempotency import (
    DynamoDBPersistenceLayer,
    IdempotencyConfig,
    idempotent_function,
)
from aws_lambda_powertools.utilities.idempotency.exceptions import IdempotencyAlreadyInProgressError

from orderflow.common import config, store
from orderflow.common.errors import ValidationError

logger = Logger()
metrics = Metrics()
app = APIGatewayHttpResolver()

MAX_LINES = 10
MAX_QTY = 99
SKU_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
IDEMPOTENCY_KEY_PATTERN = re.compile(r"^[A-Za-z0-9_-]{8,128}$")


# --------------------------------------------------------------------------- validation
def parse_order_request(body: object) -> tuple[list[dict], str]:
    """Validate the JSON body. Returns (merged [{sku, qty}], payment token)."""
    if not isinstance(body, dict):
        raise ValidationError("body must be a JSON object")
    raw_items = body.get("items")
    if not isinstance(raw_items, list) or not 1 <= len(raw_items) <= MAX_LINES:
        raise ValidationError(f"items must be a list of 1 to {MAX_LINES} entries")

    merged: dict[str, int] = {}
    for entry in raw_items:
        if not isinstance(entry, dict):
            raise ValidationError("each item must be an object with sku and qty")
        sku, qty = entry.get("sku"), entry.get("qty")
        if not isinstance(sku, str) or not SKU_PATTERN.match(sku):
            raise ValidationError("sku must be 1-64 letters, digits, '-' or '_'")
        # bool is a subclass of int in Python: reject it explicitly
        if isinstance(qty, bool) or not isinstance(qty, int) or not 1 <= qty <= MAX_QTY:
            raise ValidationError(f"qty must be an integer between 1 and {MAX_QTY}")
        merged[sku] = merged.get(sku, 0) + qty
        if merged[sku] > MAX_QTY:
            raise ValidationError(f"total quantity per sku is limited to {MAX_QTY}")

    token = body.get("paymentToken", "tok_visa")
    if not isinstance(token, str) or not 1 <= len(token) <= 64:
        raise ValidationError("paymentToken must be a string of up to 64 characters")
    return [{"sku": sku, "qty": qty} for sku, qty in merged.items()], token


def price_lines(requested: list[dict]) -> list[dict]:
    """Look prices up in the database: the client is never trusted to say what things cost."""
    stock = store.get_stock([line["sku"] for line in requested])
    unknown = [line["sku"] for line in requested if line["sku"] not in stock]
    if unknown:
        raise ValidationError(f"unknown sku: {', '.join(sorted(unknown))}")
    return [
        {"sku": line["sku"], "qty": line["qty"], "unitPrice": int(stock[line["sku"]]["price"])}
        for line in requested
    ]


# --------------------------------------------------------------------------- idempotent placement
def _place_order(payload: dict) -> dict:
    """Create the order. Wrapped by Powertools so a retried request returns the SAME order."""
    lines = price_lines(payload["items"])
    item = store.create_order(payload["user_id"], lines, payload["payment_token"])
    metrics.add_metric(name="OrdersPlaced", unit=MetricUnit.Count, value=1)
    logger.info("order placed", extra={"order_id": item["orderId"], "total": item["total"]})
    return store.public_order(item)


@cache
def _idempotent_place_order():
    persistence = DynamoDBPersistenceLayer(table_name=config.idempotency_table_name())
    idempotency_config = IdempotencyConfig(
        event_key_jmespath="idempotency_key",  # only this field identifies a duplicate request
        expires_after_seconds=24 * 60 * 60,
    )
    wrapped = idempotent_function(
        function=_place_order,
        data_keyword_argument="payload",
        persistence_store=persistence,
        config=idempotency_config,
    )
    return wrapped, idempotency_config


# --------------------------------------------------------------------------- routes
def _caller_id() -> str:
    return app.current_event.request_context.authorizer.jwt_claim["sub"]


@app.get("/health")
def health():
    return {"status": "ok", "version": config.app_version()}


@app.get("/products")
def list_products():
    return {"products": store.list_products()}


@app.post("/orders")
def create_order():
    key = app.current_event.headers.get("idempotency-key", "")
    if not IDEMPOTENCY_KEY_PATTERN.match(key):
        raise BadRequestError("Idempotency-Key header is required (8-128 letters, digits, '-' or '_')")
    try:
        raw_body = app.current_event.json_body
    except (ValueError, TypeError) as error:  # invalid JSON, or no body at all
        raise BadRequestError("body must be valid JSON") from error
    try:
        items, token = parse_order_request(raw_body)
        wrapped, idempotency_config = _idempotent_place_order()
        idempotency_config.register_lambda_context(app.lambda_context)
        user_id = _caller_id()
        order = wrapped(
            payload={
                "idempotency_key": f"{user_id}:{key}",  # scoped per user: keys never collide across users
                "user_id": user_id,
                "items": items,
                "payment_token": token,
            }
        )
    except ValidationError as error:
        raise BadRequestError(str(error)) from error
    except IdempotencyAlreadyInProgressError as error:
        # The first request with this key has not finished yet: tell the client to retry shortly
        raise ServiceError(409, "A request with this Idempotency-Key is still being processed") from error
    return order, 201


@app.get("/orders")
def list_orders():
    params = app.current_event.query_string_parameters or {}
    try:
        limit = int(params.get("limit", "25"))
    except ValueError as error:
        raise BadRequestError("limit must be a number") from error
    if not 1 <= limit <= 100:
        raise BadRequestError("limit must be between 1 and 100")
    try:
        orders, next_token = store.list_orders(_caller_id(), limit, params.get("nextToken"))
    except ValidationError as error:
        raise BadRequestError(str(error)) from error
    body = {"orders": orders}
    if next_token:
        body["nextToken"] = next_token
    return body


@app.get("/orders/<order_id>")
def get_order(order_id: str):
    item = store.get_order_item(order_id)
    # Same answer for "missing" and "someone else's": do not reveal which order ids exist
    if item is None or item["userId"] != _caller_id():
        raise NotFoundError("order not found")
    return store.public_order(item)


@logger.inject_lambda_context(correlation_id_path=correlation_paths.API_GATEWAY_HTTP)
@metrics.log_metrics(capture_cold_start_metric=True)
def handler(event, context):
    return app.resolve(event, context)
