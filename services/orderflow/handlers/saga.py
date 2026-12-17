"""The four Lambda tasks used by the Step Functions order workflow.

    reserve_inventory   take stock (idempotent)
    process_payment     charge the customer (idempotent; may raise Transient/Declined)
    release_inventory   compensation: give stock back (idempotent)
    update_order_status mark the order CONFIRMED or FAILED (idempotent)

Every task takes {"orderId": ...} (plus status/reason for the last one) and re-reads the order from
the database, so retries after a crash are always safe. Raised exception class names are matched by
the state machine's Retry/Catch rules (see common/errors.py).
"""

from aws_lambda_powertools import Logger, Metrics
from aws_lambda_powertools.metrics import MetricUnit

from orderflow.common import payments, store
from orderflow.common.errors import (
    InsufficientStock,
    OrderNotFound,
    PaymentDeclined,
    ValidationError,
)

logger = Logger()
metrics = Metrics()


def _order(event: dict) -> dict:
    order_id = event.get("orderId")
    if not isinstance(order_id, str) or not order_id:
        raise ValidationError("orderId is required")
    order = store.get_order_item(order_id)
    if order is None:
        raise OrderNotFound(order_id)
    return order


@logger.inject_lambda_context
@metrics.log_metrics
def reserve_inventory(event, context):
    order = _order(event)
    try:
        result = store.reserve_inventory(order["orderId"], order["items"])
    except InsufficientStock:
        metrics.add_metric(name="InventoryRejections", unit=MetricUnit.Count, value=1)
        raise
    logger.info("inventory reserved", extra={"order_id": order["orderId"], "result": result})
    return {"orderId": order["orderId"], "result": result}


@logger.inject_lambda_context
@metrics.log_metrics
def process_payment(event, context):
    order = _order(event)
    try:
        charge = payments.charge(order["orderId"], int(order["total"]), order["paymentToken"])
    except PaymentDeclined:
        metrics.add_metric(name="PaymentsDeclined", unit=MetricUnit.Count, value=1)
        raise
    metrics.add_metric(name="PaymentsCaptured", unit=MetricUnit.Count, value=1)
    logger.info("payment captured", extra={"order_id": order["orderId"], "charge_id": charge["chargeId"]})
    return {"orderId": order["orderId"], **charge}


@logger.inject_lambda_context
@metrics.log_metrics
def release_inventory(event, context):
    order = _order(event)
    result = store.release_inventory(order["orderId"])
    logger.info("inventory released", extra={"order_id": order["orderId"], "result": result})
    return {"orderId": order["orderId"], "result": result}


@logger.inject_lambda_context
@metrics.log_metrics
def update_order_status(event, context):
    status = event.get("status")
    if status not in ("CONFIRMED", "FAILED"):
        raise ValidationError("status must be CONFIRMED or FAILED")
    order_id = _order(event)["orderId"]
    updated = store.set_order_status(order_id, status, event.get("reason"))
    metric = "OrdersConfirmed" if status == "CONFIRMED" else "OrdersFailed"
    metrics.add_metric(name=metric, unit=MetricUnit.Count, value=1)
    logger.info("order status updated", extra={"order_id": order_id, "status": status})
    return {"orderId": order_id, "status": updated["status"]}
