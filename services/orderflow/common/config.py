"""Runtime configuration, read from environment variables at call time (so tests can set them)."""

import os


def table_name() -> str:
    return os.environ["TABLE_NAME"]


def idempotency_table_name() -> str:
    return os.environ["IDEMPOTENCY_TABLE"]


def event_bus_name() -> str:
    return os.environ["EVENT_BUS_NAME"]


def topic_arn() -> str:
    return os.environ["NOTIFICATION_TOPIC_ARN"]


def payment_limit_cents() -> int:
    """Orders above this amount are declined by the simulated payment provider."""
    return int(os.environ.get("PAYMENT_LIMIT_CENTS", "100000"))


def app_version() -> str:
    return os.environ.get("APP_VERSION", "dev")
