"""Lazily created, cached boto3 clients (reused across warm Lambda invocations)."""

from functools import cache

import boto3


@cache
def dynamodb_resource():
    return boto3.resource("dynamodb")


@cache
def dynamodb_client():
    return boto3.client("dynamodb")


@cache
def events_client():
    return boto3.client("events")


@cache
def sns_client():
    return boto3.client("sns")


def clear_caches() -> None:
    """Used by tests so each test builds clients inside its own mocked AWS context."""
    for factory in (dynamodb_resource, dynamodb_client, events_client, sns_client):
        factory.cache_clear()
