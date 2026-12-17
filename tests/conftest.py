"""Shared fixtures. AWS is fully mocked by moto: no network, no credentials, no cost."""

import os
from types import SimpleNamespace

# These must be set before the handler modules are imported (Powertools reads them at import time).
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("POWERTOOLS_SERVICE_NAME", "orderflow-test")
os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "OrderFlowTest")
os.environ.setdefault("POWERTOOLS_LOG_LEVEL", "WARNING")
os.environ["TABLE_NAME"] = "orderflow-test"
os.environ["IDEMPOTENCY_TABLE"] = "orderflow-test-idempotency"
os.environ["EVENT_BUS_NAME"] = "orderflow-test-bus"
os.environ["NOTIFICATION_TOPIC_ARN"] = "arn:aws:sns:us-east-1:123456789012:orderflow-test-notifications"
os.environ["PAYMENT_LIMIT_CENTS"] = "100000"

import boto3  # noqa: E402
import pytest  # noqa: E402
from moto import mock_aws  # noqa: E402

from orderflow.common import aws, store  # noqa: E402


@pytest.fixture
def lambda_context():
    return SimpleNamespace(
        function_name="test-fn",
        memory_limit_in_mb=128,
        invoked_function_arn="arn:aws:lambda:us-east-1:123456789012:function:test-fn",
        aws_request_id="00000000-0000-0000-0000-000000000000",
        get_remaining_time_in_millis=lambda: 30000,
    )


@pytest.fixture
def tables():
    """A mocked AWS account with the main table (+ GSI1) and the idempotency table created."""
    with mock_aws():
        aws.clear_caches()
        client = boto3.client("dynamodb", region_name="us-east-1")
        client.create_table(
            TableName=os.environ["TABLE_NAME"],
            BillingMode="PAY_PER_REQUEST",
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
                {"AttributeName": "GSI1PK", "AttributeType": "S"},
                {"AttributeName": "GSI1SK", "AttributeType": "S"},
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": "GSI1",
                    "KeySchema": [
                        {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                        {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
        )
        client.create_table(
            TableName=os.environ["IDEMPOTENCY_TABLE"],
            BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"}],
        )
        yield client
        aws.clear_caches()


@pytest.fixture
def stock(tables):
    """Three SKUs: a cheap one with plenty of stock, one with little stock, one expensive."""
    store.put_stock("widget", "Widget", 1000, 50)
    store.put_stock("gadget", "Gadget", 2500, 3)
    store.put_stock("yacht", "Yacht", 500000, 10)
