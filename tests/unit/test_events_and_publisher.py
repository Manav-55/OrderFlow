import json

import pytest
from boto3.dynamodb.types import TypeSerializer

from orderflow.common import aws, events
from orderflow.handlers import stream_publisher

_ser = TypeSerializer()


def order_item(status="PENDING", **extra):
    item = {
        "PK": "ORDER#abc",
        "SK": "META",
        "entity": "ORDER",
        "orderId": "abc",
        "userId": "user-1",
        "status": status,
        "items": [{"sku": "widget", "qty": 2, "unitPrice": 1000}],
        "total": 2000,
        "paymentToken": "tok_secret_do_not_publish",
        "createdAt": "2026-01-01T00:00:00.000Z",
        "updatedAt": "2026-01-01T00:00:00.000Z",
    }
    item.update(extra)
    return item


def image(item):
    return {key: _ser.serialize(value) for key, value in item.items()}


def record(event_name, new=None, old=None, sequence="100"):
    change = {"SequenceNumber": sequence}
    if new is not None:
        change["NewImage"] = image(new)
    if old is not None:
        change["OldImage"] = image(old)
    return {"eventName": event_name, "dynamodb": change}


# --------------------------------------------------------------------------- classification
def test_new_pending_order_is_a_placed_event():
    assert events.classify_change(None, order_item()) == events.ORDER_PLACED


@pytest.mark.parametrize(
    ("status", "expected"),
    [("CONFIRMED", events.ORDER_CONFIRMED), ("FAILED", events.ORDER_FAILED)],
)
def test_status_change_is_a_final_event(status, expected):
    assert events.classify_change(order_item("PENDING"), order_item(status)) == expected


def test_unrelated_changes_produce_no_event():
    unchanged_status = order_item(updatedAt="2026-02-02T00:00:00.000Z")
    assert events.classify_change(order_item(), unchanged_status) is None
    reservation = {"PK": "ORDER#abc", "SK": "RESERVATION", "entity": "RESERVATION"}
    stock = {"PK": "SKU#widget", "SK": "STOCK", "entity": "STOCK"}
    assert events.classify_change(None, reservation) is None
    assert events.classify_change(None, stock) is None
    assert events.classify_change(order_item(), None) is None


def test_event_detail_never_contains_the_payment_token():
    detail = events.detail_from_order(order_item("FAILED", failureReason="Payment declined"))
    assert "paymentToken" not in json.dumps(detail)
    assert detail == {
        "orderId": "abc",
        "userId": "user-1",
        "status": "FAILED",
        "total": 2000,
        "items": [{"sku": "widget", "qty": 2}],
        "failureReason": "Payment declined",
    }


# --------------------------------------------------------------------------- publisher
class FakeEvents:
    def __init__(self, fail_indexes=()):
        self.calls = []
        self.fail_indexes = set(fail_indexes)

    def put_events(self, Entries):  # noqa: N803 (boto3 parameter name)
        self.calls.append(Entries)
        results = []
        failed = 0
        for index, _ in enumerate(Entries):
            if index in self.fail_indexes:
                results.append({"ErrorCode": "InternalFailure", "ErrorMessage": "boom"})
                failed += 1
            else:
                results.append({"EventId": f"id-{index}"})
        return {"FailedEntryCount": failed, "Entries": results}


@pytest.fixture
def fake_events(monkeypatch):
    fake = FakeEvents()
    monkeypatch.setattr(aws, "events_client", lambda: fake)
    return fake


def test_publisher_emits_one_event_per_interesting_change(fake_events, lambda_context):
    touched = order_item(updatedAt="2026-02-02T00:00:00.000Z")
    batch = {
        "Records": [
            record("INSERT", new=order_item(), sequence="1"),
            record("MODIFY", new=order_item("CONFIRMED"), old=order_item(), sequence="2"),
            record("MODIFY", new=touched, old=order_item(), sequence="3"),
            record("REMOVE", old=order_item(), sequence="4"),
        ]
    }
    result = stream_publisher.handler(batch, lambda_context)

    assert result == {"batchItemFailures": []}
    sent = [entry for call in fake_events.calls for entry in call]
    assert [entry["DetailType"] for entry in sent] == [events.ORDER_PLACED, events.ORDER_CONFIRMED]
    assert all(entry["Source"] == events.SOURCE for entry in sent)
    assert all(entry["EventBusName"] == "orderflow-test-bus" for entry in sent)
    assert "tok_secret" not in json.dumps(sent)


def test_publisher_sends_at_most_ten_entries_per_call(fake_events, lambda_context):
    batch = {"Records": [record("INSERT", new=order_item(), sequence=str(n)) for n in range(1, 26)]}
    stream_publisher.handler(batch, lambda_context)
    assert [len(call) for call in fake_events.calls] == [10, 10, 5]


def test_publisher_reports_the_first_failed_record_for_retry(monkeypatch, lambda_context):
    fake = FakeEvents(fail_indexes={1, 2})
    monkeypatch.setattr(aws, "events_client", lambda: fake)
    batch = {"Records": [record("INSERT", new=order_item(), sequence=str(n)) for n in (10, 20, 30)]}

    result = stream_publisher.handler(batch, lambda_context)

    assert result == {"batchItemFailures": [{"itemIdentifier": "20"}]}


def test_publisher_ignores_an_empty_batch(fake_events, lambda_context):
    assert stream_publisher.handler({"Records": []}, lambda_context) == {"batchItemFailures": []}
    assert fake_events.calls == []
