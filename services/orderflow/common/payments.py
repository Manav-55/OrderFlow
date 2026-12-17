"""A deliberately fake payment provider, so the saga has realistic success, failure and retry paths.

Behaviour is driven by the `paymentToken` sent with the order:
    tok_visa (or any other token)  -> charge succeeds
    tok_decline                    -> PaymentDeclined (permanent): the saga compensates and fails the order
    tok_flaky                      -> first attempt raises TransientPaymentError, the retry succeeds
                                      (demonstrates Step Functions retry with backoff)
Amounts above PAYMENT_LIMIT_CENTS are also declined.
"""

from botocore.exceptions import ClientError

from . import aws, config
from .errors import PaymentDeclined, TransientPaymentError
from .store import now_iso


def _table():
    return aws.dynamodb_resource().Table(config.table_name())


def _bump_attempts(order_id: str) -> int:
    response = _table().update_item(
        Key={"PK": f"ORDER#{order_id}", "SK": "PAYMENT_ATTEMPTS"},
        UpdateExpression="ADD attempts :one",
        ExpressionAttributeValues={":one": 1},
        ReturnValues="UPDATED_NEW",
    )
    return int(response["Attributes"]["attempts"])


def charge(order_id: str, amount_cents: int, token: str) -> dict:
    """Charge the customer. Idempotent per order: charging twice captures once."""
    if token == "tok_decline":
        raise PaymentDeclined("The card was declined")
    if amount_cents > config.payment_limit_cents():
        raise PaymentDeclined("The amount exceeds the payment limit")
    if token == "tok_flaky" and _bump_attempts(order_id) < 2:
        raise TransientPaymentError("The payment provider timed out")

    charge_id = "ch_" + order_id.replace("-", "")[:16]
    try:
        _table().put_item(
            Item={
                "PK": f"ORDER#{order_id}",
                "SK": "PAYMENT",
                "entity": "PAYMENT",
                "chargeId": charge_id,
                "amount": amount_cents,
                "status": "CAPTURED",
                "capturedAt": now_iso(),
            },
            ConditionExpression="attribute_not_exists(PK)",
        )
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            raise
        # already captured by an earlier attempt: return the same result
    return {"chargeId": charge_id, "amount": amount_cents}
