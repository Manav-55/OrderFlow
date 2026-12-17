import json

import pytest

from orderflow.common import aws, events
from orderflow.handlers import notifier

DETAIL = {
    "orderId": "12345678-aaaa-bbbb-cccc-1234567890ab",
    "userId": "user-1",
    "status": "CONFIRMED",
    "total": 4500,
    "items": [{"sku": "widget", "qty": 2}, {"sku": "gadget", "qty": 1}],
}


def sqs_record(message_id, detail_type=events.ORDER_CONFIRMED, detail=None):
    envelope = {"detail-type": detail_type, "detail": detail or DETAIL}
    return {"messageId": message_id, "body": json.dumps(envelope)}


class FakeSns:
    def __init__(self, fail_when=None):
        self.published = []
        self.fail_when = fail_when

    def publish(self, **kwargs):
        if self.fail_when and self.fail_when(kwargs):
            raise RuntimeError("sns unavailable")
        self.published.append(kwargs)
        return {"MessageId": "m"}


def test_confirmed_message_is_readable():
    subject, body = notifier.render_message(events.ORDER_CONFIRMED, DETAIL)
    assert subject == "Order 12345678 confirmed"
    assert "Total: 45.00" in body
    assert "2 x widget" in body and "1 x gadget" in body


def test_failed_message_explains_why():
    detail = {**DETAIL, "status": "FAILED", "failureReason": "Payment declined"}
    subject, body = notifier.render_message(events.ORDER_FAILED, detail)
    assert "could not be completed" in subject
    assert "Payment declined" in body


def test_handler_publishes_each_message(monkeypatch, lambda_context):
    sns = FakeSns()
    monkeypatch.setattr(aws, "sns_client", lambda: sns)
    event = {"Records": [sqs_record("m1"), sqs_record("m2", events.ORDER_FAILED)]}

    result = notifier.handler(event, lambda_context)

    assert result == {"batchItemFailures": []}
    assert len(sns.published) == 2
    assert sns.published[1]["MessageAttributes"]["eventType"]["StringValue"] == events.ORDER_FAILED


def test_one_bad_message_does_not_fail_the_whole_batch(monkeypatch, lambda_context):
    sns = FakeSns(fail_when=lambda kwargs: "poison" in kwargs["Message"])
    monkeypatch.setattr(aws, "sns_client", lambda: sns)
    poison = {**DETAIL, "items": [{"sku": "poison", "qty": 1}]}
    event = {"Records": [sqs_record("good-1"), sqs_record("bad", detail=poison), sqs_record("good-2")]}

    result = notifier.handler(event, lambda_context)

    assert result == {"batchItemFailures": [{"itemIdentifier": "bad"}]}
    assert len(sns.published) == 2


def test_malformed_body_is_reported_as_a_failure(monkeypatch, lambda_context):
    monkeypatch.setattr(aws, "sns_client", lambda: FakeSns())
    event = {"Records": [{"messageId": "broken", "body": "not json"}]}
    assert notifier.handler(event, lambda_context) == {"batchItemFailures": [{"itemIdentifier": "broken"}]}


def test_unexpected_event_types_are_dropped_not_retried(monkeypatch, lambda_context):
    sns = FakeSns()
    monkeypatch.setattr(aws, "sns_client", lambda: sns)
    event = {"Records": [sqs_record("m1", detail_type=events.ORDER_PLACED)]}
    assert notifier.handler(event, lambda_context) == {"batchItemFailures": []}
    assert sns.published == []


@pytest.mark.parametrize("missing", ["orderId", "total"])
def test_incomplete_detail_is_a_failure(monkeypatch, lambda_context, missing):
    monkeypatch.setattr(aws, "sns_client", lambda: FakeSns())
    detail = {key: value for key, value in DETAIL.items() if key != missing}
    result = notifier.handler({"Records": [sqs_record("x", detail=detail)]}, lambda_context)
    assert result == {"batchItemFailures": [{"itemIdentifier": "x"}]}
