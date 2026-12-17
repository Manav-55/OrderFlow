"""SQS -> SNS: tell the customer how their order ended.

EventBridge puts OrderConfirmed / OrderFailed events on an SQS queue; this function drains it and
publishes a human-readable message to an SNS topic (email in dev). Messages that keep failing move
to the dead-letter queue after 3 receives, and the CloudWatch alarm on that queue pages you.

Uses SQS partial batch responses: one bad message does not force the good ones to be reprocessed.
"""

import json

from aws_lambda_powertools import Logger, Metrics
from aws_lambda_powertools.metrics import MetricUnit

from orderflow.common import aws, config, events

logger = Logger()
metrics = Metrics()


def render_message(detail_type: str, detail: dict) -> tuple[str, str]:
    """Return (subject, body). Kept separate so it is trivial to unit test."""
    short_id = detail["orderId"][:8]
    total = f"{detail['total'] / 100:.2f}"
    lines = [f"  {item['qty']} x {item['sku']}" for item in detail.get("items", [])]
    if detail_type == events.ORDER_CONFIRMED:
        subject = f"Order {short_id} confirmed"
        headline = "Your order is confirmed."
    else:
        subject = f"Order {short_id} could not be completed"
        headline = f"Your order could not be completed: {detail.get('failureReason', 'unknown reason')}."
    body = "\n".join([headline, "", f"Order: {detail['orderId']}", f"Total: {total}", *lines])
    return subject[:100], body


def _process(record: dict) -> None:
    envelope = json.loads(record["body"])  # the EventBridge event
    detail_type = envelope["detail-type"]
    if detail_type not in (events.ORDER_CONFIRMED, events.ORDER_FAILED):
        logger.warning("ignoring unexpected event", extra={"detail_type": detail_type})
        return
    subject, body = render_message(detail_type, envelope["detail"])
    aws.sns_client().publish(
        TopicArn=config.topic_arn(),
        Subject=subject,
        Message=body,
        MessageAttributes={"eventType": {"DataType": "String", "StringValue": detail_type}},
    )
    metrics.add_metric(name="NotificationsSent", unit=MetricUnit.Count, value=1)


@logger.inject_lambda_context
@metrics.log_metrics
def handler(event, context):
    failures = []
    for record in event.get("Records", []):
        try:
            _process(record)
        except Exception:
            logger.exception("notification failed", extra={"message_id": record.get("messageId")})
            failures.append({"itemIdentifier": record["messageId"]})
    return {"batchItemFailures": failures}
