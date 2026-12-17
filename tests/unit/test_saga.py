import pytest

from orderflow.common import store
from orderflow.common.errors import (
    InvalidTransition,
    OrderNotFound,
    PaymentDeclined,
    TransientPaymentError,
    ValidationError,
)
from orderflow.handlers import saga
from tests.helpers import available, new_order


def test_reserve_inventory_task(tables, stock, lambda_context):
    order = new_order(lines=[{"sku": "widget", "qty": 4, "unitPrice": 1000}])
    result = saga.reserve_inventory({"orderId": order["orderId"]}, lambda_context)
    assert result == {"orderId": order["orderId"], "result": "RESERVED"}
    assert available("widget") == 46


def test_task_rejects_an_unknown_order(tables, lambda_context):
    with pytest.raises(OrderNotFound):
        saga.reserve_inventory({"orderId": "nope"}, lambda_context)


def test_task_requires_an_order_id(tables, lambda_context):
    with pytest.raises(ValidationError):
        saga.process_payment({}, lambda_context)


def test_payment_succeeds_and_is_idempotent(tables, stock, lambda_context):
    order = new_order()
    first = saga.process_payment({"orderId": order["orderId"]}, lambda_context)
    second = saga.process_payment({"orderId": order["orderId"]}, lambda_context)
    assert first["chargeId"] == second["chargeId"]
    assert first["amount"] == order["total"]


def test_declined_card_raises_a_permanent_error(tables, stock, lambda_context):
    order = new_order(token="tok_decline")
    with pytest.raises(PaymentDeclined):
        saga.process_payment({"orderId": order["orderId"]}, lambda_context)


def test_amount_over_the_limit_is_declined(tables, stock, lambda_context):
    order = new_order(lines=[{"sku": "yacht", "qty": 1, "unitPrice": 500000}])
    with pytest.raises(PaymentDeclined):
        saga.process_payment({"orderId": order["orderId"]}, lambda_context)


def test_flaky_provider_fails_once_then_succeeds(tables, stock, lambda_context):
    order = new_order(token="tok_flaky")
    with pytest.raises(TransientPaymentError):
        saga.process_payment({"orderId": order["orderId"]}, lambda_context)
    assert saga.process_payment({"orderId": order["orderId"]}, lambda_context)["chargeId"]


def test_release_task_compensates_a_reservation(tables, stock, lambda_context):
    order = new_order(lines=[{"sku": "widget", "qty": 4, "unitPrice": 1000}])
    saga.reserve_inventory({"orderId": order["orderId"]}, lambda_context)
    result = saga.release_inventory({"orderId": order["orderId"]}, lambda_context)
    assert result["result"] == "RELEASED"
    assert available("widget") == 50


def test_status_update_confirms_an_order_and_is_idempotent(tables, stock, lambda_context):
    order = new_order()
    event = {"orderId": order["orderId"], "status": "CONFIRMED"}
    assert saga.update_order_status(event, lambda_context)["status"] == "CONFIRMED"
    assert saga.update_order_status(event, lambda_context)["status"] == "CONFIRMED"  # a retried step


def test_status_update_records_the_failure_reason(tables, stock, lambda_context):
    order = new_order()
    saga.update_order_status(
        {"orderId": order["orderId"], "status": "FAILED", "reason": "Payment declined"}, lambda_context
    )
    assert store.get_order_item(order["orderId"])["failureReason"] == "Payment declined"


def test_a_finished_order_cannot_change_its_mind(tables, stock, lambda_context):
    order = new_order()
    saga.update_order_status({"orderId": order["orderId"], "status": "CONFIRMED"}, lambda_context)
    with pytest.raises(InvalidTransition):
        saga.update_order_status({"orderId": order["orderId"], "status": "FAILED"}, lambda_context)


def test_status_must_be_a_final_state(tables, stock, lambda_context):
    order = new_order()
    with pytest.raises(ValidationError):
        saga.update_order_status({"orderId": order["orderId"], "status": "PENDING"}, lambda_context)
